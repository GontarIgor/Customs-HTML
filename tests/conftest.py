from pathlib import Path

import pytest

URL = "https://www.dns-shop.ru/product/abc123/test-pylesos/"


@pytest.fixture
def sample_html() -> str:
    return (Path(__file__).parent / "fixtures" / "sample_page.html").read_text(encoding="utf-8")
