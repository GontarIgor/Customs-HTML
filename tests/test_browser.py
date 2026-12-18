import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

from app.config import Settings
from app.core.product import FetchError, ProductFetcher

FIXTURE = Path(__file__).parent / "fixtures" / "sample_page.html"
PRODUCT_PATH = "/product/abc123/test-pylesos/"


def _jpeg(color, size=(300, 300), pad=0) -> bytes:
    image = Image.new("RGB", size, color)
    for x in range(0, size[0], 20):
        for y in range(size[1]):
            image.putpixel((x, y), (255 - color[0], 255 - color[1], 255 - color[2]))
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    return buf.getvalue() + b"\0" * pad


class _Site:
    def __init__(self):
        self.routes: dict[str, tuple] = {}
        self.requests: list[str] = []
        self.hosts: list[str] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                site.requests.append(self.path)
                site.hosts.append(self.headers.get("Host", "").split(":")[0])
                route = site.routes.get(self.path.split("?")[0])
                if route is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status, ctype, body, extra = route
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                for key, value in extra.items():
                    self.send_header(key, value)
                if "no-length" not in extra.get("X-Mode", ""):
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def add(self, path, body, ctype="text/html; charset=utf-8", status=200, **extra):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.routes[path] = (status, ctype, body, extra)


@pytest.fixture
def site():
    s = _Site()
    s.thread.start()
    yield s
    s.server.shutdown()
    s.server.server_close()


def _populate(site):
    base = site.base
    html = FIXTURE.read_text(encoding="utf-8").replace("https://c.dns-shop.ru", base)
    site.add("/catalog/i5063510/", b"", status=302, Location=PRODUCT_PATH)
    site.add(PRODUCT_PATH, html)
    chars = (
        "<html><body><h1>x</h1>"
        + "".join(
            f'<div class="product-characteristics__spec">'
            f'<div class="product-characteristics__spec-title">П{i}</div>'
            f'<div class="product-characteristics__spec-value">З{i}</div></div>'
            for i in range(5)
        )
        + "</body></html>"
    )
    site.add("/product/characteristics/abc123/test-pylesos/", chars)
    driver = (
        "<html><body>"
        f'<a href="{base}/files/manual-full.pdf">Полная инструкция</a>'
        '<a href="https://evil.example.com/x.pdf">Чужой файл</a>'
        "</body></html>"
    )
    site.add("/product/driver/abc123/test-pylesos/", driver)
    jpg = "image/jpeg"
    site.add("/thumb/st1/fit/0/0/aaa/photo1.jpg", _jpeg((200, 30, 30)), jpg)
    site.add("/thumb/st1/fit/200/200/aaa/photo1.jpg", _jpeg((200, 30, 30), (200, 200)), jpg)
    site.add("/thumb/st1/fit/0/0/bbb/photo2.jpg", _jpeg((30, 200, 30)), jpg)
    # больше лимита в 1 МБ
    site.add("/thumb/st1/fit/0/0/ccc/photo3.jpg", _jpeg((30, 30, 200), pad=1_200_000), jpg)
    site.add("/catalog/i1/", "<html><body>Доступ запрещён</body></html>", status=403)
    site.add("/catalog/i2/", "<html><body><p>Подтвердите, что вы не робот</p></body></html>")


@pytest.fixture
def settings(site, tmp_path):
    _populate(site)
    return Settings(
        data_dir=tmp_path,
        catalog_prefix=f"{site.base}/catalog/i",
        allowed_domain="127.0.0.1",
        pause_min=0,
        pause_max=0,
        retention_days=1,
        chromium_sandbox=False,
        browser_channel=None,
        max_download_mb=1,
        max_image_pixels=4_000_000,
        allow_http=True,
        worker_enabled=False,
    )


@pytest.fixture
def fetcher(settings):
    f = ProductFetcher(settings, fast=True)
    f.start()
    yield f
    f.close()


def test_fetch_from_local_site(fetcher, site):
    info = fetcher.fetch("5063510")
    assert info["code"] == "5063510"
    assert info["name"].startswith("Пылесос Тест")
    assert info["url"] == site.base + PRODUCT_PATH
    raw = info["_image_bytes"]
    good = [u for u, v in raw.items() if isinstance(v, bytes)]
    assert len(good) == 2
    assert all(u.startswith(site.base) for u in raw)
    assert info["images"] == list(raw)
    assert all("px" in r or "error" in r for r in info["image_report"])
    # характеристики взяты с отдельной страницы (их больше)
    assert len(info["characteristics"]) == 5
    doc_urls = [d["url"] for d in info["documents"]]
    assert f"{site.base}/files/manual-full.pdf" in doc_urls
    assert not any("evil.example.com" in u for u in doc_urls)
    assert not any("drv.dns-shop.ru" in u for u in doc_urls)


def test_oversized_image_recorded_as_error(fetcher, site):
    info = fetcher.fetch("5063510")
    big = [u for u in info["_image_bytes"] if "photo3" in u]
    assert big, info["_image_bytes"].keys()
    assert info["_image_bytes"][big[0]] == "файл больше 1 МБ"
    assert {"url": big[0], "error": "файл больше 1 МБ"} in info["image_report"]


def test_oversized_body_without_length_rejected(fetcher, site):
    url = f"{site.base}/big-nolen.jpg"
    site.add("/big-nolen.jpg", _jpeg((10, 10, 10), pad=1_300_000), "image/jpeg", **{"X-Mode": "no-length"})
    assert fetcher.browser.download(url) == "файл больше 1 МБ"


def test_disallowed_url_not_downloaded(fetcher, site):
    result = fetcher.browser.download("https://evil.example.com/a.jpg")
    assert isinstance(result, str) and "запрещ" in result


def test_forbidden_gives_short_error(fetcher):
    with pytest.raises(FetchError, match="HTTP 403") as exc:
        fetcher.fetch("1")
    assert exc.value.short_message == "Сайт отклонил запрос (HTTP 403)"
    assert str(exc.value) == exc.value.short_message


def test_page_without_name_gives_short_error(fetcher):
    with pytest.raises(FetchError) as exc:
        fetcher.fetch("2")
    assert str(exc.value) == (
        "Страница не вернула название товара (капча, товар снят или изменилась разметка)"
    )


def test_network_failure_gives_short_error(settings):
    settings.catalog_prefix = "http://127.0.0.1:1/catalog/i"
    f = ProductFetcher(settings, fast=True)
    f.start()
    try:
        with pytest.raises(FetchError) as exc:
            f.fetch("5")
    finally:
        f.close()
    message = exc.value.short_message
    assert "\n" not in message and 0 < len(message) <= 200


def test_close_is_idempotent(settings):
    f = ProductFetcher(settings, fast=True)
    f.start()
    f.close()
    f.close()


def test_no_debug_files_written(fetcher, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fetcher.fetch("5063510")
    assert not list(tmp_path.glob("debug_*"))


def _localhost(site) -> str:
    # тот же сервер, но хост «localhost» не входит в allowed_domain=127.0.0.1
    return site.base.replace("127.0.0.1", "localhost")


def test_download_redirect_to_disallowed_host_blocked(fetcher, site):
    target = _localhost(site) + "/thumb/st1/fit/0/0/bbb/photo2.jpg"
    site.add("/redir.jpg", b"", status=302, Location=target)
    result = fetcher.browser.download(f"{site.base}/redir.jpg")
    assert result == "адрес запрещён"
    assert "localhost" not in site.hosts


def test_main_page_redirect_to_disallowed_host_gives_short_error(fetcher, site):
    site.add("/catalog/i3/", b"", status=302, Location=_localhost(site) + PRODUCT_PATH)
    with pytest.raises(FetchError) as exc:
        fetcher.fetch("3")
    assert exc.value.short_message == "Сайт перенаправил на запрещённый адрес"
    # страницы Chromium загружает сам: запрос по редиректу может уйти,
    # но ответ отбрасывается


def test_subpage_redirect_to_disallowed_host_skipped(fetcher, site):
    site.add("/product/characteristics/abc123/test-pylesos/", b"", status=302,
             Location=_localhost(site) + "/product/characteristics/abc123/test-pylesos/")
    site.add("/product/driver/abc123/test-pylesos/", b"", status=302,
             Location=_localhost(site) + "/product/driver/abc123/test-pylesos/")
    info = fetcher.fetch("5063510")
    assert info["name"].startswith("Пылесос Тест")
    assert len(info["characteristics"]) == 3  # с основной страницы
    assert not any("manual-full" in d["url"] for d in info["documents"])


def test_subresource_to_disallowed_host_blocked(fetcher, site):
    html = (
        "<html><head><script type=\"application/ld+json\">"
        '{"@type":"Product","name":"Товар с чужой картинкой"}</script></head><body>'
        f'<img src="{_localhost(site)}/thumb/st1/fit/0/0/bbb/photo2.jpg"></body></html>'
    )
    site.add("/catalog/i4/", html)
    info = fetcher.fetch("4")
    assert info["name"] == "Товар с чужой картинкой"
    assert "localhost" not in site.hosts


def test_second_redirect_hop_to_disallowed_host_discarded(fetcher, site):
    target = _localhost(site) + "/thumb/st1/fit/0/0/bbb/photo2.jpg"
    site.add("/hop1.jpg", b"", status=302, Location="/hop2.jpg")
    site.add("/hop2.jpg", b"", status=302, Location=target)
    assert fetcher.browser.download(f"{site.base}/hop1.jpg") == "адрес запрещён"


def test_page_navigation_is_native_not_route_fetch(fetcher, site, monkeypatch):
    from playwright.sync_api import Route

    calls = []
    original = Route.fetch

    def spy(self, *args, **kwargs):
        calls.append((self.request.url, kwargs.get("timeout")))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Route, "fetch", spy)
    info = fetcher.fetch("5063510")
    fetched = [url for url, _ in calls]
    assert not any("/catalog/" in u or "/product/" in u for u in fetched)
    assert any("photo2" in u for u in fetched)
    assert all(t == fetcher.browser.t.download for _, t in calls)
    assert info["name"]


def test_blocked_navigation_logged_once_and_subresources_at_debug(fetcher, site, caplog):
    import logging

    html = (
        "<html><head><script type=\"application/ld+json\">"
        '{"@type":"Product","name":"Т"}</script></head><body>'
        f'<img src="{_localhost(site)}/a.jpg"></body></html>'
    )
    site.add("/catalog/i6/", html)
    target = _localhost(site) + "/x.jpg"
    site.add("/r6.jpg", b"", status=302, Location=target)
    with caplog.at_level(logging.DEBUG, logger="app.core.browser"):
        fetcher.fetch("6")
        fetcher.browser.download(f"{site.base}/r6.jpg")
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    sub = [r for r in caplog.records if "/a.jpg" in r.getMessage()]
    assert sub and all(r.levelno == logging.DEBUG for r in sub)
    assert len([r for r in warnings if "/x.jpg" in r.getMessage()]) == 1


def test_context_blocks_service_workers(settings):
    from app.core.browser import Browser
    seen = {}

    class FakePwBrowser:
        def new_context(self, **kwargs):
            seen.update(kwargs)
            raise RuntimeError("stop")

    b = Browser(settings, fast=True)
    b._browser = FakePwBrowser()
    with pytest.raises(RuntimeError):
        b._new_context()
    assert seen.get("service_workers") == "block"


def test_failed_placeholder_probe_cached_per_host(settings):
    from app.core.browser import Browser
    calls = []
    b = Browser(settings, fast=True)
    b.download = lambda url, context=None: calls.append(url) or "HTTP 500"
    url = "https://c.dns-shop.ru/thumb/st1/fit/0/0/aaa/photo1.jpg"
    assert b._placeholder_hash(None, url) is None
    assert b._placeholder_hash(None, url.replace("aaa", "bbb")) is None
    assert len(calls) == 1


def test_network_failure_message_is_russian(settings):
    settings.catalog_prefix = "http://127.0.0.1:1/catalog/i"
    f = ProductFetcher(settings, fast=True)
    f.start()
    try:
        with pytest.raises(FetchError) as exc:
            f.fetch("5")
    finally:
        f.close()
    assert exc.value.short_message.startswith("Сайт недоступен")


@pytest.mark.parametrize("raw, expected", [
    ("Page.goto: net::ERR_CERT_AUTHORITY_INVALID at https://x/", "сертификат"),
    ("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x/", "Сайт недоступен"),
    ("Page.goto: Timeout 30000ms exceeded.", "не ответил"),
])
def test_network_errors_translated(raw, expected):
    from app.core.product import friendly_error
    assert expected in friendly_error(raw)
