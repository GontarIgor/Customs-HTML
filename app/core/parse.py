import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

SPEC_SELECTOR = ".product-characteristics__spec"
MAX_CANDIDATES = 40

DOC_LINK_SELECTOR = "a.product-card-description-drivers__item-link"
FILE_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".djvu", ".rtf", ".txt", ".odt", ".xls", ".xlsx",
    ".exe", ".msi", ".zip", ".rar", ".7z", ".dmg", ".pkg", ".apk", ".bin", ".img", ".iso", ".cab", ".inf", ".deb",
}
DOC_HOSTS = {"drv.dns-shop.ru"}
EXCLUDED_LINK_HOSTS = {"club.dns-shop.ru"}


def is_allowed_url(url: str, domain: str, allow_http: bool = False) -> bool:
    """Только https (http при allow_http), без userinfo, хост = domain или *.domain."""
    try:
        parsed = urlparse((url or "").strip())
        scheme = parsed.scheme.lower()
        if scheme != "https" and not (allow_http and scheme == "http"):
            return False
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        parsed.port  # проверка корректности порта
    except ValueError:
        return False
    domain = domain.lower()
    return bool(host) and (host == domain or host.endswith("." + domain))


def _iter_jsonld(soup: BeautifulSoup):
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (json.JSONDecodeError, TypeError):
            continue

        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph")
            if isinstance(graph, list):
                for graph_item in graph:
                    if isinstance(graph_item, dict):
                        yield graph_item
            else:
                yield item


def _find_product_jsonld(soup: BeautifulSoup) -> dict:
    for item in _iter_jsonld(soup):
        kind = item.get("@type")
        if kind == "Product" or (isinstance(kind, list) and "Product" in kind):
            return item
    return {}


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _meta(soup: BeautifulSoup, prop: str) -> str:
    tag = soup.find("meta", attrs={"property": prop})
    if not tag:
        tag = soup.find("meta", attrs={"name": prop})
    return _clean(tag.get("content")) if tag else ""


_NOISE_SELECTORS = [
    ".product-characteristics__spec-value-filter-icon",
    ".characteristic-description-popup__icon",
    "[data-show-all-values]",
]


def parse_characteristics(html: str) -> dict[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    result: dict[str, str] = {}

    def collect(rows, title_selector: str, value_selector: str):
        for row in rows:
            for noise in row.select(", ".join(_NOISE_SELECTORS)):
                noise.decompose()

            title = row.select_one(title_selector)
            value = row.select_one(value_selector)
            if title and value:
                key = _clean(title.get_text(" ", strip=True))
                val = _clean(value.get_text(" ", strip=True))
                if key and key not in result:
                    result[key] = val

    collect(
        soup.select(SPEC_SELECTOR),
        ".product-characteristics__spec-title",
        ".product-characteristics__spec-value",
    )

    if not result:
        rows = [
            row for row in soup.select('[class*="spec"]')
            if not row.select('[class*="spec"]')
        ]
        collect(rows, '[class*="title"]', '[class*="value"]')

    if not result:
        for dt in soup.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            if dd:
                key = _clean(dt.get_text(" ", strip=True))
                value = _clean(dd.get_text(" ", strip=True))
                if key and key not in result:
                    result[key] = value

    return result


GALLERY_SELECTOR = '[class*="product-images"], [class*="images-slider"]'
_IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _as_list(value) -> list:
    if not value:
        return []
    return value if isinstance(value, list) else [value]


def _is_image_url(url: str) -> bool:
    if not url.lower().startswith(("http://", "https://")):
        return False
    path = url.split("?")[0].lower()
    return path.endswith(_IMG_EXT) or "/thumb/" in path


def _srcset_best(srcset: str) -> str:
    candidates = [part.strip().split()[0] for part in srcset.split(",") if part.strip()]
    return candidates[-1] if candidates else ""


def _image_size_score(url: str) -> int:
    match = re.search(r"/(\d{2,4})/(\d{2,4})/", url)
    return int(match.group(1)) * int(match.group(2)) if match else 10**9


_SIZE_IN_PATH = re.compile(r"(/fit/(?:wm/)?)(\d+)/(\d+)/")


def _collect_image_candidates(soup: BeautifulSoup, base_url: str = "", extra: list[str] | None = None) -> list[str]:
    ld = _find_product_jsonld(soup)
    found: list[str] = []

    for value in _as_list(ld.get("image")):
        found.append(value.get("url", "") if isinstance(value, dict) else str(value))
    found.append(_meta(soup, "og:image"))

    for gallery in soup.select(GALLERY_SELECTOR):
        for tag in gallery.select("img, source, a"):
            for attr in ("src", "data-src", "data-original", "data-lazy", "href"):
                found.append(tag.get(attr) or "")
            for attr in ("srcset", "data-srcset"):
                found.append(_srcset_best(tag.get(attr) or ""))

    found.extend(extra or [])

    urls: list[str] = []
    for raw in found:
        raw = (raw or "").strip()
        if not raw or raw.startswith("data:"):
            continue
        url = urljoin(base_url, raw) if base_url else raw
        if _is_image_url(url):
            urls.append(url)
    return urls


def _image_key(url: str) -> str:
    name = url.split("?")[0].rsplit("/", 1)[-1].lower()
    return name[:-5] if name.endswith((".jpg.webp", ".png.webp", ".jpeg.webp")) else name


def parse_images(soup: BeautifulSoup, base_url: str, domain: str, limit: int = MAX_CANDIDATES,
                 extra: list[str] | None = None, allow_http: bool = False) -> list[str]:
    best: dict[str, tuple[int, str]] = {}
    order: list[str] = []
    for url in _collect_image_candidates(soup, base_url, extra):
        if not is_allowed_url(url, domain, allow_http):
            continue
        key = _image_key(url)
        score = _image_size_score(url)
        if key not in best:
            best[key] = (score, url)
            order.append(key)
        else:
            old_score, old_url = best[key]
            if score > old_score or (score == old_score and old_url.endswith(".webp") and not url.endswith(".webp")):
                best[key] = (score, url)

    return [best[key][1] for key in order][:limit]


def _looks_like_download(link, url: str) -> bool:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    css = " ".join(link.get("class") or []).lower()
    return (
        Path(parsed.path).suffix.lower() in FILE_EXTENSIONS
        or link.has_attr("download")
        or host in DOC_HOSTS
        or any(word in css for word in ("driver", "download", "document"))
    )


def parse_documents(html: str, base_url: str, domain: str, all_links: bool = False,
                    allow_http: bool = False) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    if all_links:
        links = soup.select("a[href]")
    else:
        links = soup.select(f'{DOC_LINK_SELECTOR}, a[href*="drv.dns-shop.ru"]')

    docs: list[dict] = []
    seen: set[str] = set()
    for link in links:
        href = (link.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = urljoin(base_url, href) if base_url else href
        if not is_allowed_url(url, domain, allow_http):
            continue
        if url in seen or urlparse(url).netloc.lower() in EXCLUDED_LINK_HOSTS:
            continue
        if all_links and not _looks_like_download(link, url):
            continue
        seen.add(url)

        title_el = link.select_one(".product-card-description-drivers__item-desc")
        sub_el = link.select_one(".product-card-description-drivers__item-sub-desc")
        title = (
            _clean(title_el.get_text(" ", strip=True)) if title_el
            else _clean(link.get_text(" ", strip=True)) or _clean(link.get("title") or link.get("aria-label"))
        )
        docs.append({
            "title": title or Path(url.split("?")[0]).name or url,
            "url": url,
            "details": _clean(sub_el.get_text(" ", strip=True)) if sub_el else "",
        })
    return docs


def parse_product_page(html: str, url: str, domain: str, allow_http: bool = False) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    ld = _find_product_jsonld(soup)

    offers = ld.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    if not isinstance(offers, dict):
        offers = {}

    brand = ld.get("brand")
    if isinstance(brand, dict):
        brand = brand.get("name")

    images = parse_images(soup, url, domain, allow_http=allow_http)

    h1 = soup.find("h1")
    name = (
        _clean(ld.get("name"))
        or _clean(h1.get_text(" ", strip=True) if h1 else "")
        or _meta(soup, "og:title")
    )

    availability = _clean(str(offers.get("availability", ""))).rsplit("/", 1)[-1]

    return {
        "url": url,
        "name": name,
        "brand": _clean(str(brand or "")),
        "sku": _clean(str(ld.get("sku", ""))),
        "availability": availability,
        "description": _clean(ld.get("description")) or _meta(soup, "og:description"),
        "image": images[0] if images else "",
        "images": images,
        "characteristics": parse_characteristics(html),
        "documents": parse_documents(html, url, domain, allow_http=allow_http),
    }


def characteristics_url(product_url: str) -> str:
    if "/product/characteristics/" in product_url:
        return product_url
    return product_url.replace("/product/", "/product/characteristics/", 1)


def driver_url(product_url: str) -> str:
    if "/product/driver/" in product_url:
        return product_url
    return product_url.replace("/product/", "/product/driver/", 1)
