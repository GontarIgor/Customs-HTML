import os
from dataclasses import dataclass
from pathlib import Path

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return default


def _num(name: str, default, cast):
    value = os.environ.get(name, "").strip()
    return cast(value) if value else default


@dataclass
class Settings:
    data_dir: Path
    catalog_prefix: str
    allowed_domain: str
    pause_min: float
    pause_max: float
    retention_days: int
    chromium_sandbox: bool
    browser_channel: str | None
    max_download_mb: int
    max_image_pixels: int
    allow_http: bool = False
    worker_enabled: bool = True


def load_settings() -> Settings:
    env = os.environ
    return Settings(
        data_dir=Path(env.get("DATA_DIR") or "/data"),
        catalog_prefix=env.get("CATALOG_PREFIX") or "https://www.dns-shop.ru/catalog/i",
        allowed_domain=(env.get("ALLOWED_DOMAIN") or "dns-shop.ru").strip().lower(),
        pause_min=_num("PAUSE_MIN", 3.0, float),
        pause_max=_num("PAUSE_MAX", 7.0, float),
        retention_days=_num("RETENTION_DAYS", 30, int),
        chromium_sandbox=_bool("CHROMIUM_SANDBOX", True),
        browser_channel=(env.get("BROWSER_CHANNEL") or "").strip() or None,
        max_download_mb=_num("MAX_DOWNLOAD_MB", 20, int),
        max_image_pixels=_num("MAX_IMAGE_PIXELS", 40_000_000, int),
        allow_http=_bool("ALLOW_HTTP_FOR_TESTS", False),
        worker_enabled=_bool("WORKER_ENABLED", True),
    )
