import io
from pathlib import Path

import openpyxl
import pymupdf
import pytest
from PIL import Image

from app.core.export import save_products_xlsx
from app.core.header import HeaderError, prepare_header
from app.core.images import open_image, prepare_pictures
from app.core.pdf import save_product_pdf

FIXTURES = Path(__file__).parent / "fixtures"
MAX = 40_000_000


def _png(img: Image.Image, fmt="PNG") -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _rect(color, size=(200, 200)) -> bytes:
    img = Image.new("RGB", size, "white")
    img.paste(Image.new("RGB", (size[0] // 2, size[1] // 2), color), (0, 0))
    return _png(img)


def _blank_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(path))
    return path


def test_bomb_rejected():
    big = _png(Image.new("1", (12000, 12000)))
    with pytest.raises(ValueError):
        open_image(big, MAX)


def test_tiff_rejected():
    with pytest.raises(ValueError):
        open_image(_png(Image.new("RGB", (10, 10)), "TIFF"), MAX)


def test_garbage_rejected():
    with pytest.raises(ValueError):
        open_image(b"not an image", MAX)


def test_transparency_on_white():
    img = Image.new("RGBA", (4, 4), (255, 0, 0, 0))
    out = open_image(_png(img), MAX)
    assert out.mode == "RGB" and out.getpixel((0, 0)) == (255, 255, 255)


def test_same_layout_different_color_not_duplicate():
    pics, errors, dups = prepare_pictures(
        {"a": _rect("green"), "b": _rect("blue")}, ["a", "b"], MAX)
    assert len(pics) == 2 and dups == 0 and errors == []


def test_resized_copy_is_duplicate_keeps_larger():
    pics, _, dups = prepare_pictures(
        {"a": _rect("green", (100, 100)), "b": _rect("green", (400, 400))}, ["a", "b"], MAX)
    assert len(pics) == 1 and dups == 1 and pics[0].width == 400


def test_missing_and_error_values():
    pics, errors, dups = prepare_pictures({"a": "HTTP 403"}, ["a", "zz"], MAX)
    assert pics == [] and dups == 0
    assert errors[0] == {"url": "a", "error": "HTTP 403"}
    assert errors[1] == {"url": "zz", "error": "не скачано"}


def test_long_characteristic_builds(tmp_path):
    info = {"name": "x", "characteristics": {"Совместимость": "модель X; " * 1500}}
    before = repr(info)
    assert save_product_pdf(info, tmp_path / "a.pdf", [], None).exists()
    assert repr(info) == before


def test_pdf_with_picture(tmp_path):
    pic = open_image(_rect("green", (1200, 800)), MAX)
    out = save_product_pdf({"name": "Т", "description": "d"}, tmp_path / "p.pdf", [pic], None)
    assert len(pymupdf.open(out)[0].get_images()) == 1


def test_pdf_with_word_header(tmp_path):
    hdr = prepare_header(FIXTURES / "header.docx", tmp_path)
    out = save_product_pdf({"name": "Тест"}, tmp_path / "b.pdf", [], hdr)
    assert "ООО «Пример»" in pymupdf.open(out)[0].get_text()


def test_empty_header_rejected(tmp_path):
    with pytest.raises(HeaderError):
        prepare_header(_blank_pdf(tmp_path / "blank.pdf"), tmp_path)


def test_corrupt_headers_rejected(tmp_path):
    bad_pdf = tmp_path / "bad.pdf"
    bad_pdf.write_bytes(b"garbage")
    with pytest.raises(HeaderError):
        prepare_header(bad_pdf, tmp_path)
    bad_docx = tmp_path / "bad.docx"
    bad_docx.write_bytes(b"")  # LibreOffice renders non-empty garbage as text
    with pytest.raises(HeaderError):
        prepare_header(bad_docx, tmp_path)
    with pytest.raises(HeaderError):
        prepare_header(tmp_path / "x.txt", tmp_path)


def test_xlsx_safe(tmp_path):
    p = save_products_xlsx(
        [{"code": "1", "name": "A\x0bB", "_secret": "s",
          "characteristics": {"F": "=HYPERLINK(1)"}}], tmp_path / "t.xlsx")
    ws = openpyxl.load_workbook(p).active
    assert ws.title == "Товары"
    row = [c.value for c in ws[2]]
    assert "AB" in row and "'=HYPERLINK(1)" in row
    assert "Хар: F" in [c.value for c in ws[1]]
    assert "s" not in row


def test_xlsx_escapes_only_formulas(tmp_path):
    p = save_products_xlsx(
        [{"code": "1", "characteristics": {"Темп.": "-20 °C", "Тел.": "+7 900", "A": "@x",
                                           "F": "=1+1"}}], tmp_path / "t.xlsx")
    row = [c.value for c in openpyxl.load_workbook(p).active[2]]
    assert "-20 °C" in row and "+7 900" in row and "@x" in row and "'=1+1" in row


def _fake_soffice(tmp_path, body):
    script = tmp_path / "soffice"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    return str(script)


def test_soffice_timeout_kills_process_group(tmp_path, monkeypatch):
    import os
    import app.core.header as header
    monkeypatch.setattr(header, "_find_soffice", lambda: _fake_soffice(tmp_path, "sleep 30 & wait"))
    monkeypatch.setattr(header, "CONVERT_TIMEOUT", 0.5)
    killed = []
    real_killpg = os.killpg

    def spy(pgid, sig):
        killed.append(pgid)
        real_killpg(pgid, sig)
    monkeypatch.setattr(header.os, "killpg", spy)
    src = tmp_path / "h.docx"
    src.write_bytes(b"x")
    with pytest.raises(HeaderError, match="превышено время ожидания"):
        prepare_header(src, tmp_path / "out")
    assert len(killed) == 1


def test_soffice_failure_logs_stderr(tmp_path, monkeypatch, caplog):
    import app.core.header as header
    monkeypatch.setattr(header, "_find_soffice",
                        lambda: _fake_soffice(tmp_path, "echo 'javaldx boom' >&2; exit 3"))
    src = tmp_path / "h.docx"
    src.write_bytes(b"x")
    with pytest.raises(HeaderError):
        prepare_header(src, tmp_path / "out")
    assert "javaldx boom" in caplog.text
