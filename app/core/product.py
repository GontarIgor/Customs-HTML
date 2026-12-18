"""Сбор товара: три страницы (товар, характеристики, документация) → dict.

Перенесено из main.py (get_product_info, _merge_documents). Сеть — только
через app.core.browser.Browser.
"""
import logging

from app.config import Settings
from app.core.browser import BlockedRedirectError, Browser, FetchError, error_text
from app.core.parse import (
    DOC_LINK_SELECTOR,
    SPEC_SELECTOR,
    characteristics_url,
    driver_url,
    is_allowed_url,
    parse_characteristics,
    parse_documents,
    parse_product_page,
)
from app.core.sku import build_product_url

CERT_MESSAGE = ("Не доверен сертификат сайта (корпоративный прокси?): положите корневой "
                "сертификат прокси в certs/proxy-ca.crt и перезапустите сервис")
UNREACHABLE_MESSAGE = "Сайт недоступен"
TIMEOUT_MESSAGE = "Сайт не ответил вовремя"


def friendly_error(text: str) -> str:
    """Понятное сообщение для частых сетевых ошибок браузера; прочее — как есть."""
    if "net::ERR_CERT_" in text or "ERR_SSL" in text:
        return CERT_MESSAGE
    if "Timeout" in text and "exceeded" in text:
        return TIMEOUT_MESSAGE
    if "net::ERR_" in text:
        code = text.split("net::", 1)[1].split()[0]
        return f"{UNREACHABLE_MESSAGE} ({code})"
    return text

__all__ = ["FetchError", "ProductFetcher", "merge_documents"]

log = logging.getLogger(__name__)

DRIVER_SELECTOR = f'{DOC_LINK_SELECTOR}, a[href*="drv.dns-shop.ru"]'
NO_NAME_MESSAGE = "Страница не вернула название товара (капча, товар снят или изменилась разметка)"


def merge_documents(*groups: list[dict]) -> list[dict]:
    merged: list[dict] = []
    seen: set[str] = set()
    for group in groups:
        for doc in group:
            if doc["url"] not in seen:
                seen.add(doc["url"])
                merged.append(doc)
    return merged


class ProductFetcher:
    def __init__(self, s: Settings, fast: bool = False):
        self.s = s
        self.browser = Browser(s, fast=fast)

    def start(self) -> None:
        self.browser.start()

    def close(self) -> None:
        self.browser.close()

    def _allowed(self, url: str) -> bool:
        return is_allowed_url(url, self.s.allowed_domain, self.s.allow_http)

    def fetch(self, code: str) -> dict:
        try:
            return self._fetch(code)
        except FetchError:
            raise
        except Exception as error:
            log.warning("Ошибка загрузки товара %s: %s", code, error_text(error))
            raise FetchError(friendly_error(str(error) or error.__class__.__name__)) from error

    def _fetch(self, code: str) -> dict:
        s = self.s
        url = build_product_url(code, s.catalog_prefix)
        main = self.browser.load_page(
            url, wait_selector=SPEC_SELECTOR, scroll=True, expand=True,
            collect_images=True, reject_blocked=True)
        final_url = main.url

        info = parse_product_page(main.html, final_url, s.allowed_domain, allow_http=s.allow_http)
        if not info.get("name"):
            raise FetchError(NO_NAME_MESSAGE)

        info["code"] = str(code).strip()
        info["image_report"] = main.image_report
        info["images"] = main.image_urls
        info["image"] = main.image_urls[0] if main.image_urls else ""
        info["_image_bytes"] = main.image_bytes
        main_count = len(info["characteristics"])

        if "/product/" not in final_url:
            return info

        chars_url = characteristics_url(final_url)
        if self._allowed(chars_url):
            try:
                chars = self.browser.load_page(
                    chars_url, wait_selector=SPEC_SELECTOR, scroll=True, expand=True)
            except BlockedRedirectError:
                log.warning("Страница характеристик %s перенаправила на запрещённый адрес",
                            chars_url)
            else:
                page_chars = parse_characteristics(chars.html)
                if page_chars and len(page_chars) >= main_count:
                    info["characteristics"] = page_chars
        else:
            log.warning("Адрес характеристик не разрешён: %s", chars_url)

        docs_url = driver_url(final_url)
        if self._allowed(docs_url):
            try:
                docs = self.browser.load_page(docs_url, wait_selector=DRIVER_SELECTOR, scroll=True)
                page_docs = parse_documents(
                    docs.html, docs.url, s.allowed_domain, all_links=True, allow_http=s.allow_http)
                if len(page_docs) <= 2:
                    log.info("На странице документации %s найдено ссылок: %d",
                             docs_url, len(page_docs))
                info["documents"] = merge_documents(page_docs, info.get("documents") or [])
            except Exception as error:
                log.warning("Не удалось получить страницу документации %s: %s",
                            docs_url, error_text(error))
        else:
            log.warning("Адрес документации не разрешён: %s", docs_url)

        return info
