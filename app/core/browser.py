"""Playwright: запуск браузера, загрузка страниц и фото.

Единственный модуль, который ходит в сеть к сайту. Перенесено из main.py
(fetch_html, _browse_viewer, _browse_gallery, _settle, _browser_download,
_placeholder_hash, _is_placeholder, _download_with_report,
_download_page_images) с исправлениями: браузер запускается один раз,
контекст создаётся на каждую страницу, скачивание ограничено по размеру и
только по разрешённым адресам, debug_*.html не пишутся.
"""
import io
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from PIL import Image as PILImage

from app.config import Settings
from app.core.images import dhash, open_image
from app.core.parse import _SIZE_IN_PATH, _srcset_best, is_allowed_url, parse_images

log = logging.getLogger(__name__)

MAX_IMAGES = 12
BLOCKED_STATUSES = {401, 403, 429}
PLACEHOLDER_MESSAGE = "сервер вернул заглушку «Ошибка доступа»"
DISALLOWED_MESSAGE = "адрес запрещён"
REDIRECT_BLOCKED_MESSAGE = "Сайт перенаправил на запрещённый адрес"

VIEWER_OPEN = ".product-images-slider__main-img, .product-images-slider__main"
VIEWER_IMG = ".media-viewer-image__main-img"
VIEWER_NEXT = ".media-viewer-image__control_right"
VIEWER_CLOSE = ".media-viewer__close"
VIEWER_TITLE = ".media-viewer__title_active"

_VIEWER_SRC_JS = """() => {
    const i = document.querySelector('.media-viewer-image__main-img');
    return i ? (i.getAttribute('src') || i.currentSrc || '') : '';
}"""

_VIEWER_READY_JS = """(prev) => {
    const i = document.querySelector('.media-viewer-image__main-img');
    const s = i && i.getAttribute('src');
    return !!s && s !== prev && i.complete && i.naturalWidth > 0;
}"""

GALLERY_NEXT_ARROW = ".product-images-slider__arrow_next"
GALLERY_THUMBS = '[class*="product-images"] [class*="thumb"]'
_GALLERY_IMAGES_JS = """() => Array.from(document.querySelectorAll(
    '[class*="product-images"] img, [class*="product-images"] source'
)).flatMap(el => [el.currentSrc, el.getAttribute('src'), el.getAttribute('data-src'),
                  el.getAttribute('srcset'), el.getAttribute('data-srcset')]).filter(Boolean)"""

EXPAND_BUTTON = ".product-characteristics__expand"


class FetchError(Exception):
    """Короткое понятное сообщение об ошибке загрузки товара."""

    def __init__(self, short_message: str):
        self.short_message = short_line(short_message)
        super().__init__(self.short_message)

    def __str__(self) -> str:
        return self.short_message


class BlockedRedirectError(FetchError):
    """Страница перенаправила на адрес вне разрешённого домена."""

    def __init__(self, short_message: str = REDIRECT_BLOCKED_MESSAGE):
        super().__init__(short_message)


def short_line(message, limit: int = 200) -> str:
    text = str(message or "").strip()
    first = text.splitlines()[0].strip() if text else ""
    return first[:limit]


def error_text(error: BaseException) -> str:
    first = short_line(error)
    return short_line(f"{error.__class__.__name__}: {first}" if first else error.__class__.__name__)


@dataclass(frozen=True)
class Timings:
    """Ожидания в миллисекундах. Значения по умолчанию — как в main.py."""
    goto: int = 30000
    after_goto: int = 2000
    wait_selector: int = 10000
    scroll_steps_with_selector: int = 20
    scroll_steps: int = 8
    scroll_pause: int = 500
    expand_click: int = 3000
    expand_pause: int = 700
    viewer_open: int = 5000
    viewer_visible: int = 8000
    viewer_title: int = 2000
    viewer_src: int = 6000
    viewer_next: int = 2000
    viewer_hide: int = 2000
    viewer_close: int = 1500
    networkidle: int = 2500
    settle_pause: int = 900
    gallery_arrow: int = 2000
    thumb_click: int = 1500
    download: int = 20000


FAST_TIMINGS = Timings(
    goto=10000, after_goto=50, wait_selector=300, scroll_steps_with_selector=2,
    scroll_steps=1, scroll_pause=20, expand_click=300, expand_pause=20,
    viewer_open=200, viewer_visible=300, viewer_title=100, viewer_src=300,
    viewer_next=200, viewer_hide=100, viewer_close=100, networkidle=300,
    settle_pause=20, gallery_arrow=200, thumb_click=200, download=10000,
)


@dataclass
class PageResult:
    html: str
    url: str
    status: int | None
    image_urls: list[str] = field(default_factory=list)
    image_report: list[dict] = field(default_factory=list)
    image_bytes: dict[str, bytes | str] = field(default_factory=dict)


def launch_browser(playwright, s: Settings):
    return playwright.chromium.launch(
        headless=True, chromium_sandbox=s.chromium_sandbox, channel=s.browser_channel)


def _image_width(raw: bytes) -> int:
    try:
        return PILImage.open(io.BytesIO(raw)).size[0]
    except Exception:
        return 0


class Browser:
    """Один Chromium на процесс; новый контекст на каждую страницу."""

    def __init__(self, s: Settings, fast: bool = False):
        self.s = s
        self.t = FAST_TIMINGS if fast else Timings()
        self._playwright = None
        self._browser = None
        self._placeholder_hashes: dict[str, int | None] = {}
        parsed = urlparse(s.catalog_prefix)
        self._referer = f"{parsed.scheme}://{parsed.netloc}/"
        self._catalog_origin = (parsed.scheme.lower(), parsed.netloc.lower())

    # --- жизненный цикл ---

    def start(self) -> None:
        if self._browser is not None:
            return
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            self._browser = launch_browser(self._playwright, self.s)
        except Exception:
            self._playwright.stop()
            self._playwright = None
            raise

    def close(self) -> None:
        browser, self._browser = self._browser, None
        playwright, self._playwright = self._playwright, None
        if browser is not None:
            try:
                browser.close()
            except Exception as error:
                log.warning("Не удалось закрыть браузер: %s", error_text(error))
        if playwright is not None:
            try:
                playwright.stop()
            except Exception as error:
                log.warning("Не удалось остановить Playwright: %s", error_text(error))

    def _new_context(self):
        if self._browser is None:
            raise FetchError("Браузер не запущен")
        context = self._browser.new_context(locale="ru-RU", service_workers="block")
        # Переходы основного фрейма на запрещённые адреса (в т.ч. по редиректу).
        blocked: list[str] = []
        # Страницы, открытые для скачивания картинок (см. _download).
        download_pages: set = set()
        context._dns_blocked = blocked
        context._dns_download_pages = download_pages

        def is_main_navigation(request) -> bool:
            try:
                return request.is_navigation_request() and request.frame.parent_frame is None
            except Exception:
                return True

        def is_download(request) -> bool:
            try:
                return request.frame.page in download_pages
            except Exception:
                return False

        def block(request, url: str) -> None:
            if is_main_navigation(request):
                blocked.append(url)
                log.warning("Переход на запрещённый адрес отклонён: %s", url[:200])
            else:
                log.debug("Запрос к стороннему адресу отклонён: %s", url[:200])

        def guard(route):
            request = route.request
            url = request.url
            try:
                if not self._request_allowed(url):
                    block(request, url)
                    route.abort("blockedbyclient")
                    return
                if not (request.is_navigation_request() and is_download(request)):
                    # Страницы сайта Chromium загружает сам (как page.goto в main.py).
                    route.continue_()
                    return
                # Скачивание картинки: Playwright не перехватывает шаги редиректа,
                # поэтому запрос выполняем сами без следования редиректам и
                # проверяем Location до того, как браузер пойдёт по нему.
                response = route.fetch(max_redirects=0, timeout=self.t.download)
                location = response.headers.get("location")
                if 300 <= response.status < 400 and location:
                    target = urljoin(url, location)
                    if not self._request_allowed(target):
                        block(request, target)
                        route.abort("blockedbyclient")
                        return
                route.fulfill(response=response)
            except Exception as error:
                log.info("Запрос %s не выполнен: %s", url[:200], error_text(error))
                try:
                    route.abort("failed")
                except Exception:
                    pass

        def watch(request):
            # Шаги редиректа в route не попадают: фиксируем их здесь, ответ
            # такой страницы будет отброшен (_goto). Первичные запросы уже
            # проверены в guard.
            if request.redirected_from is not None and not self._request_allowed(request.url):
                block(request, request.url)

        context.route("**/*", guard)
        context.on("request", watch)
        return context

    def _allowed(self, url: str) -> bool:
        return is_allowed_url(url, self.s.allowed_domain, self.s.allow_http)

    def _request_allowed(self, url: str) -> bool:
        if url.startswith(("data:", "blob:", "about:")):
            return True
        if self._allowed(url):
            return True
        try:
            parsed = urlparse(url)
            return (parsed.scheme.lower(), parsed.netloc.lower()) == self._catalog_origin
        except ValueError:
            return False

    def _goto(self, context, page, url: str, **kwargs):
        """page.goto; редирект на запрещённый адрес → BlockedRedirectError."""
        blocked = context._dns_blocked
        before = len(blocked)
        try:
            response = page.goto(url, **kwargs)
        except Exception:
            if len(blocked) > before:
                raise BlockedRedirectError() from None
            raise
        final = response.url if response is not None else page.url
        if (len(blocked) > before or not self._request_allowed(final)
                or not self._request_allowed(page.url)):
            raise BlockedRedirectError()
        return response

    # --- скачивание файлов ---

    def download(self, url: str, context=None) -> bytes | str:
        """bytes при успехе, иначе строка с причиной."""
        if not self._allowed(url):
            return DISALLOWED_MESSAGE
        if context is None:
            context = self._new_context()
            try:
                return self._download(context, url)
            finally:
                context.close()
        return self._download(context, url)

    def _download(self, context, url: str) -> bytes | str:
        limit = self.s.max_download_mb * 1024 * 1024
        too_big = f"файл больше {self.s.max_download_mb} МБ"
        page = context.new_page()
        download_pages = getattr(context, "_dns_download_pages", None)
        if download_pages is not None:
            download_pages.add(page)
        try:
            page.set_extra_http_headers(
                {"Accept": "image/webp,image/jpeg,image/png,image/*;q=0.8,*/*;q=0.5"})
            response = self._goto(context, page, url, referer=self._referer,
                                  timeout=self.t.download)
            if response is None:
                return "нет ответа от сервера"
            if not response.ok:
                return f"HTTP {response.status}"
            length = (response.headers.get("content-length") or "").strip()
            if length.isdigit() and int(length) > limit:
                return too_big
            body = response.body()
            if len(body) > limit:
                return too_big
            return body
        except BlockedRedirectError:
            return DISALLOWED_MESSAGE
        except Exception as error:
            return error_text(error)
        finally:
            if download_pages is not None:
                download_pages.discard(page)
            try:
                page.close()
            except Exception:
                pass

    def _placeholder_hash(self, context, sample_url: str) -> int | None:
        host = urlparse(sample_url).netloc
        if host in self._placeholder_hashes:
            return self._placeholder_hashes[host]

        match = _SIZE_IN_PATH.search(sample_url)
        if not match:
            return None

        probe = sample_url[:match.start()] + f"{match.group(1)}7/7/" + sample_url[match.end():]
        raw = self.download(probe, context)
        if not isinstance(raw, bytes):
            self._placeholder_hashes[host] = None  # не повторять неудачную пробу для хоста
            return None

        result = None
        try:
            image = open_image(raw, self.s.max_image_pixels)
            if image.width >= 100:
                result = dhash(image)
        except Exception:
            pass
        self._placeholder_hashes[host] = result
        return result

    def _is_placeholder(self, raw: bytes, signature: int | None) -> bool:
        if signature is None:
            return False
        try:
            return bin(dhash(open_image(raw, self.s.max_image_pixels)) ^ signature).count("1") <= 4
        except Exception:
            return False

    def _download_with_report(self, context, url: str, report: list) -> bytes | str:
        raw = self.download(url, context)
        if isinstance(raw, str):
            report.append({"url": url, "error": raw})
            return raw
        if self._is_placeholder(raw, self._placeholder_hash(context, url)):
            report.append({"url": url, "error": PLACEHOLDER_MESSAGE})
            return PLACEHOLDER_MESSAGE
        report.append({"url": url, "px": _image_width(raw)})
        return raw

    # --- фото на странице ---

    def _viewer_src(self, page) -> str:
        try:
            return (page.evaluate(_VIEWER_SRC_JS) or "").strip()
        except Exception:
            return ""

    def _wait_viewer_src(self, page, previous: str | None) -> str:
        try:
            page.wait_for_function(_VIEWER_READY_JS, arg=previous or "", timeout=self.t.viewer_src)
        except Exception:
            pass
        return self._viewer_src(page)

    def _browse_viewer(self, page, limit: int = MAX_IMAGES) -> list[str]:
        t = self.t
        try:
            page.evaluate("window.scrollTo(0, 0)")
            page.locator(VIEWER_OPEN).first.click(timeout=t.viewer_open)
            page.wait_for_selector(VIEWER_IMG, state="visible", timeout=t.viewer_visible)
        except Exception:
            return []

        total = limit
        try:
            match = re.search(r"\d+", page.locator(VIEWER_TITLE).first.inner_text(timeout=t.viewer_title))
            if match:
                total = min(int(match.group()), limit)
        except Exception:
            pass

        found: list[str] = []
        current = self._wait_viewer_src(page, None)
        for _ in range(total):
            if not current:
                break
            absolute = urljoin(page.url, current)
            if absolute in found:
                break
            found.append(absolute)
            if len(found) >= total:
                break
            try:
                page.locator(VIEWER_NEXT).first.click(timeout=t.viewer_next)
            except Exception:
                break
            following = self._wait_viewer_src(page, current)
            if not following or following == current:
                break
            current = following

        try:
            page.keyboard.press("Escape")
            page.wait_for_selector(VIEWER_IMG, state="hidden", timeout=t.viewer_hide)
        except Exception:
            try:
                page.locator(VIEWER_CLOSE).first.click(timeout=t.viewer_close)
            except Exception:
                pass
        return found

    def _settle(self, page) -> None:
        try:
            page.wait_for_load_state("networkidle", timeout=self.t.networkidle)
        except Exception:
            pass
        page.wait_for_timeout(self.t.settle_pause)

    def _browse_gallery(self, page, max_clicks: int = MAX_IMAGES + 3) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()

        def snapshot() -> None:
            try:
                values = page.evaluate(_GALLERY_IMAGES_JS)
            except Exception:
                return
            for value in values or []:
                value = str(value).strip()
                if " " in value or "," in value:
                    value = _srcset_best(value)
                if value and not value.startswith("data:") and value not in seen:
                    seen.add(value)
                    found.append(value)

        try:
            page.evaluate("window.scrollTo(0, 0)")
        except Exception:
            pass
        snapshot()

        stale = 0
        for _ in range(max_clicks):
            try:
                arrows = [a for a in page.locator(GALLERY_NEXT_ARROW).all() if a.is_visible()]
            except Exception:
                break
            if not arrows:
                break
            before = len(found)
            for arrow in arrows:
                try:
                    arrow.click(timeout=self.t.gallery_arrow)
                except Exception:
                    pass
            self._settle(page)
            snapshot()
            stale = stale + 1 if len(found) == before else 0
            if stale >= 3:
                break

        try:
            thumbs = page.locator(GALLERY_THUMBS).all()
        except Exception:
            thumbs = []
        for thumb in thumbs[:MAX_IMAGES * 2]:
            try:
                if thumb.is_visible():
                    thumb.click(timeout=self.t.thumb_click)
                    self._settle(page)
                    snapshot()
            except Exception:
                pass
        return found

    def _download_page_images(self, context, content: str, page_url: str,
                              browsed: list[str], exclusive: bool, result: PageResult) -> None:
        if exclusive and browsed:
            image_urls = [u for u in dict.fromkeys(browsed) if self._allowed(u)]
        else:
            soup = BeautifulSoup(content, "html.parser")
            image_urls = parse_images(soup, page_url, self.s.allowed_domain,
                                      extra=browsed, allow_http=self.s.allow_http)
        for image_url in image_urls:
            result.image_bytes[image_url] = self._download_with_report(
                context, image_url, result.image_report)
        result.image_urls = image_urls

    # --- загрузка страницы ---

    def load_page(self, url: str, wait_selector: str | None = None, scroll: bool = False,
                  expand: bool = False, collect_images: bool = False,
                  reject_blocked: bool = False) -> PageResult:
        """Открывает страницу в новом контексте; при collect_images скачивает фото.

        reject_blocked: ответ 401/403/429 → FetchError сразу после перехода.
        """
        t = self.t
        context = self._new_context()
        try:
            page = context.new_page()
            response = self._goto(context, page, url, timeout=t.goto,
                                  wait_until="domcontentloaded")
            status = response.status if response is not None else None
            if reject_blocked and status in BLOCKED_STATUSES:
                raise FetchError(f"Сайт отклонил запрос (HTTP {status})")
            page.wait_for_timeout(t.after_goto)

            if wait_selector:
                try:
                    page.wait_for_selector(wait_selector, timeout=t.wait_selector)
                except Exception:
                    pass

            if scroll:
                last_count = -1
                stable = 0
                steps = t.scroll_steps_with_selector if wait_selector else t.scroll_steps
                for i in range(steps):
                    page.mouse.wheel(0, 2000)
                    page.wait_for_timeout(t.scroll_pause)
                    count = page.locator(wait_selector).count() if wait_selector else 0
                    stable = stable + 1 if count == last_count else 0
                    last_count = count
                    if wait_selector and i >= 5 and stable >= 3:
                        break

            if expand:
                for button in page.locator(EXPAND_BUTTON).all():
                    try:
                        if "Свернуть" not in button.inner_text():
                            button.click(timeout=t.expand_click)
                            page.wait_for_timeout(t.expand_pause)
                    except Exception:
                        pass

            viewer_urls: list[str] = []
            gallery_urls: list[str] = []
            if collect_images:
                viewer_urls = self._browse_viewer(page)
                if not viewer_urls:
                    gallery_urls = self._browse_gallery(page)
            content = page.content()
            result = PageResult(html=content, url=page.url, status=status)
            if collect_images:
                self._download_page_images(
                    context, content, page.url, viewer_urls or gallery_urls,
                    exclusive=bool(viewer_urls), result=result)
            return result
        finally:
            try:
                context.close()
            except Exception as error:
                log.warning("Не удалось закрыть контекст: %s", error_text(error))
