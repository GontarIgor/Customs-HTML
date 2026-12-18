import pytest

from app.config import load_settings
from app.core.parse import (
    characteristics_url, driver_url, is_allowed_url, parse_characteristics,
    parse_documents, parse_images, parse_product_page,
)
from app.core.sku import build_product_url, parse_sku_list, safe_filename
from bs4 import BeautifulSoup
from tests.conftest import URL

D = "dns-shop.ru"


def test_parse_sample_page(sample_html):
    info = parse_product_page(sample_html, URL, D)
    assert info["name"] == "Пылесос Тест VC-100 (образец)"
    assert info["brand"] == "Тест" and info["availability"] == "InStock"
    assert len(info["images"]) == 3
    assert info["characteristics"]["Мощность"] == "2000 Вт"
    assert [d["url"] for d in info["documents"]] == ["https://drv.dns-shop.ru/manual.pdf"]


def test_documents_only_https_allowed_domain(sample_html):
    urls = [d["url"] for d in parse_documents(sample_html, URL, D, all_links=True)]
    assert urls == ["https://drv.dns-shop.ru/manual.pdf"]


def test_documents_default_mode_filters_domain():
    html = '<a class="product-card-description-drivers__item-link" href="https://evil.com/a.pdf">x</a>' \
           '<a href="http://drv.dns-shop.ru/b.pdf">y</a>'
    assert parse_documents(html, URL, D) == []
    assert [d["url"] for d in parse_documents(html, URL, D, allow_http=True)] == ["http://drv.dns-shop.ru/b.pdf"]


def test_images_filtered_by_domain():
    soup = BeautifulSoup('<div class="product-images"><img src="https://evil.com/a.jpg">'
                         '<img src="https://c.dns-shop.ru/b.jpg"><img src="http://c.dns-shop.ru/c.jpg"></div>',
                         "html.parser")
    assert parse_images(soup, URL, D) == ["https://c.dns-shop.ru/b.jpg"]
    assert len(parse_images(soup, URL, D, allow_http=True)) == 2


def test_is_allowed_url():
    assert is_allowed_url("https://c.dns-shop.ru/a.jpg", D)
    assert is_allowed_url("HTTPS://DNS-Shop.RU:443/a.jpg", D)
    assert not is_allowed_url("http://c.dns-shop.ru/a.jpg", D)
    assert is_allowed_url("http://c.dns-shop.ru/a.jpg", D, allow_http=True)
    assert not is_allowed_url("https://evil-dns-shop.ru/a.jpg", D)
    assert not is_allowed_url("https://169.254.169.254/x.jpg", D)
    assert not is_allowed_url("https://dns-shop.ru@evil.com/", D)
    assert not is_allowed_url("JAVASCRIPT:alert(1)", D)
    assert not is_allowed_url("file:///etc/passwd", D)
    assert not is_allowed_url("", D)


def test_sku_list_and_filename():
    assert parse_sku_list("Код товара\n5063510\n5063510;12,bad.sku") == (["5063510", "12"], ["bad.sku"])
    assert safe_filename("CON") == "_CON" and safe_filename("123") == "123"
    assert safe_filename("lpt1") == "_lpt1" and safe_filename("a/b") == "a_b"


def test_build_product_url():
    assert build_product_url("5063510", "https://www.dns-shop.ru/catalog/i") == \
        "https://www.dns-shop.ru/catalog/i5063510/"
    with pytest.raises(ValueError):
        build_product_url("", "p")
    with pytest.raises(ValueError):
        build_product_url("a/b", "p")


def test_urls():
    assert characteristics_url(URL) == "https://www.dns-shop.ru/product/characteristics/abc123/test-pylesos/"
    assert driver_url(URL) == "https://www.dns-shop.ru/product/driver/abc123/test-pylesos/"
    assert parse_characteristics("<dl><dt>A</dt><dd>1</dd></dl>") == {"A": "1"}


def test_settings(monkeypatch):
    for k in ("DATA_DIR", "PAUSE_MIN", "BROWSER_CHANNEL", "ALLOW_HTTP_FOR_TESTS", "WORKER_ENABLED", "CHROMIUM_SANDBOX"):
        monkeypatch.delenv(k, raising=False)
    s = load_settings()
    assert (s.pause_min, s.pause_max, s.retention_days) == (3, 7, 30)
    assert s.chromium_sandbox and s.worker_enabled and not s.allow_http
    assert s.browser_channel is None and s.max_download_mb == 20 and s.max_image_pixels == 40_000_000
    assert s.catalog_prefix == "https://www.dns-shop.ru/catalog/i" and s.allowed_domain == "dns-shop.ru"
    monkeypatch.setenv("CHROMIUM_SANDBOX", "off")
    monkeypatch.setenv("ALLOW_HTTP_FOR_TESTS", "Yes")
    monkeypatch.setenv("BROWSER_CHANNEL", "chrome")
    monkeypatch.setenv("PAUSE_MIN", "0.5")
    s = load_settings()
    assert not s.chromium_sandbox and s.allow_http and s.browser_channel == "chrome" and s.pause_min == 0.5
