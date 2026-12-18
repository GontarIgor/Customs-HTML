import io
import json
import zipfile
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.config import Settings
from app.web import create_app

FIXTURES = Path(__file__).parent / "fixtures"


def make_settings(tmp_path, **kw):
    base = dict(data_dir=tmp_path, catalog_prefix="https://www.dns-shop.ru/catalog/i",
                allowed_domain="dns-shop.ru", pause_min=0, pause_max=0, retention_days=30,
                chromium_sandbox=True, browser_channel=None, max_download_mb=20,
                max_image_pixels=40_000_000, worker_enabled=False)
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        yield c


def pdf_bytes(text="Шапка"):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Header text")
    data = doc.tobytes()
    doc.close()
    return data


def xlsx_bytes(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def skus_of(client, response):
    return [i["sku"] for i in client.get("/api" + response.headers["location"]).json()["items"]]


@pytest.fixture
def finished_job(client, tmp_path):
    r = client.post("/jobs", data={"skus": "111\n222\n333"}, follow_redirects=False)
    job_id = r.headers["location"].rsplit("/", 1)[1]
    folder = client.app.state.worker.job_dir(job_id)
    (folder / "pdf").mkdir(parents=True)
    db = client.app.state.db
    for pos, sku in enumerate(["111", "222"]):
        (folder / "pdf" / f"{sku}.pdf").write_bytes(pdf_bytes())
        data = {"code": sku, "name": f"Товар {sku}", "characteristics": {"Цвет": "красный"},
                "documents": [], "images": []}
        db.set_item(job_id, pos, status="ok", name=f"Товар {sku}",
                    data_json=json.dumps(data, ensure_ascii=False),
                    docs_json=json.dumps([{"title": "Инструкция", "url": "https://dns-shop.ru/a.pdf",
                                           "details": ""}]))
    db.set_item(job_id, 2, status="err", message="Не найден")
    (folder / "errors.txt").write_text("333\tНе найден\n", encoding="utf-8")
    (folder / ".images_111.txt").write_text("hidden")
    return job_id


def test_create_job_from_text(client):
    r = client.post("/jobs", data={"skus": "5063510\n123"}, follow_redirects=False)
    assert r.status_code == 303
    assert skus_of(client, r) == ["5063510", "123"]


def test_create_job_from_xlsx_numbers(client):
    data = xlsx_bytes([["Код товара"], [5063510], [123.0]])
    r = client.post("/jobs", data={"skus": ""}, files={"file": ("a.xlsx", data, XLSX_MIME)},
                    follow_redirects=False)
    assert r.status_code == 303
    assert skus_of(client, r) == ["5063510", "123"]


def test_combined_text_and_xlsx_dedup(client):
    data = xlsx_bytes([["sku"], ["222"], ["111"], ["333"]])
    r = client.post("/jobs", data={"skus": "111 222"}, files={"file": ("a.xlsx", data, XLSX_MIME)},
                    follow_redirects=False)
    assert skus_of(client, r) == ["111", "222", "333"]


def test_xlsx_without_sku_column_400(client):
    data = xlsx_bytes([["Название"], ["x"]])
    r = client.post("/jobs", data={"skus": ""}, files={"file": ("a.xlsx", data, XLSX_MIME)})
    assert r.status_code == 400


def test_bad_xlsx_400(client):
    r = client.post("/jobs", data={"skus": ""}, files={"file": ("a.xlsx", b"junk", XLSX_MIME)})
    assert r.status_code == 400


def test_xlsx_too_many_rows_400(client):
    data = xlsx_bytes([["sku"]] + [[str(i)] for i in range(5001)])
    r = client.post("/jobs", data={"skus": ""}, files={"file": ("a.xlsx", data, XLSX_MIME)})
    assert r.status_code == 400


def test_empty_input_400(client):
    r = client.post("/jobs", data={"skus": "  "})
    assert r.status_code == 400
    assert "Не найдено ни одного SKU" in r.text


def test_invalid_skus_reported(client):
    r = client.post("/jobs", data={"skus": "111 bad$sku"}, follow_redirects=False)
    assert r.status_code == 303
    assert "skipped=" in r.headers["location"]
    page = client.get(r.headers["location"])
    assert "bad$sku" in page.text


def test_unknown_job_404(client):
    assert client.get("/jobs/000000000000").status_code == 404
    assert client.get("/api/jobs/000000000000").status_code == 404
    assert client.get("/api/jobs/zzz").status_code == 404
    assert client.get("/jobs/000000000000/zip").status_code == 404
    assert client.post("/jobs/000000000000/stop").status_code == 404


def test_pages_render(client):
    assert client.get("/").status_code == 200
    assert client.get("/headers").status_code == 200
    assert client.get("/health").json() == {"status": "ok", "worker": False, "browser": True}
    assert client.get("/static/app.js").status_code == 200


def test_bad_header_rejected(client):
    r = client.post("/headers", files={"file": ("h.pdf", b"not a pdf", "application/pdf")},
                    data={"name": "x"})
    assert r.status_code == 400
    assert not list((client.app.state.settings.data_dir / "headers").glob("*"))
    assert client.get("/headers").status_code == 200


def test_header_requires_name_and_extension(client):
    r = client.post("/headers", files={"file": ("h.pdf", pdf_bytes(), "application/pdf")},
                    data={"name": "  "})
    assert r.status_code == 400
    r = client.post("/headers", files={"file": ("h.exe", b"x", "application/octet-stream")},
                    data={"name": "x"})
    assert r.status_code == 400


def test_header_pdf_upload_and_delete(client):
    r = client.post("/headers", files={"file": ("h.pdf", pdf_bytes(), "application/pdf")},
                    data={"name": "Моя шапка"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Моя шапка" in client.get("/headers").text
    assert "Моя шапка" in client.get("/").text
    hid = client.app.state.db.list_headers()[0]["id"]
    j = client.post("/jobs", data={"skus": "111", "header_id": str(hid)}, follow_redirects=False)
    assert j.status_code == 303
    client.post(f"/headers/{hid}/delete", follow_redirects=False)
    assert "Моя шапка" not in client.get("/headers").text
    assert client.get("/").status_code == 200


def test_header_docx_upload(client):
    data = (FIXTURES / "header.docx").read_bytes()
    r = client.post("/headers", files={"file": ("header.docx", data, "application/octet-stream")},
                    data={"name": "Word шапка"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Word шапка" in client.get("/headers").text


def test_zip_contains_pdfs(client, finished_job):
    r = client.get(f"/jobs/{finished_job}/zip")
    assert r.status_code == 200
    assert f"cards_{finished_job}.zip" in r.headers["content-disposition"]
    names = sorted(zipfile.ZipFile(io.BytesIO(r.content)).namelist())
    assert names == ["errors.txt", "pdf/111.pdf", "pdf/222.pdf"] or \
        names == ["111.pdf", "222.pdf", "errors.txt"]


def test_zip_nothing_404(client):
    r = client.post("/jobs", data={"skus": "1"}, follow_redirects=False)
    assert client.get(r.headers["location"] + "/zip").status_code == 404


def test_xlsx_download(client, finished_job, tmp_path):
    r = client.get(f"/jobs/{finished_job}/xlsx")
    assert r.status_code == 200
    assert f"products_{finished_job}.xlsx" in r.headers["content-disposition"]
    ws = load_workbook(io.BytesIO(r.content)).active
    assert ws.max_row == 3


def test_pdf_served(client, finished_job):
    r = client.get(f"/jobs/{finished_job}/pdf/111")
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF")
    assert "inline" in r.headers["content-disposition"]
    assert client.get(f"/jobs/{finished_job}/pdf/333").status_code == 404


def test_pdf_path_traversal_404(client, finished_job):
    assert client.get(f"/jobs/{finished_job}/pdf/..%2F..%2Fapp.db").status_code == 404
    assert client.get(f"/jobs/{finished_job}/pdf/..%2Ferrors.txt").status_code == 404


def test_api_shape_no_data_json(client, finished_job):
    body = client.get(f"/api/jobs/{finished_job}").json()
    assert "data_json" not in json.dumps(body)
    assert body["job"]["state"] == "stopped" or body["job"]["state"] == "done"
    assert body["job"]["counts"]["ok"] == 2
    first = body["items"][0]
    assert first["sku"] == "111"
    assert first["pdf"] == f"/jobs/{finished_job}/pdf/111"
    assert first["docs"][0]["title"] == "Инструкция"
    assert body["items"][2]["pdf"] is None


def test_stop_and_retry(client):
    r = client.post("/jobs", data={"skus": "1 2"}, follow_redirects=False)
    job_url = r.headers["location"]
    s = client.post(job_url + "/stop", follow_redirects=False)
    assert s.status_code == 303
    api = client.get("/api" + job_url).json()
    assert api["job"]["counts"]["stopped"] == 2
    client.post(job_url + "/retry", follow_redirects=False)
    api = client.get("/api" + job_url).json()
    assert api["job"]["counts"]["wait"] == 2


def test_header_conversion_runs_off_event_loop(client, monkeypatch):
    import asyncio
    import app.web as web
    seen = {}
    real = web.prepare_header

    def spy(src, work_dir):
        try:
            asyncio.get_running_loop()
            seen["on_loop"] = True
        except RuntimeError:
            seen["on_loop"] = False
        return real(src, work_dir)

    monkeypatch.setattr(web, "prepare_header", spy)
    r = client.post("/headers", files={"file": ("h.pdf", pdf_bytes(), "application/pdf")},
                    data={"name": "x"}, follow_redirects=False)
    assert r.status_code == 303
    assert seen == {"on_loop": False}


def test_xlsx_parse_runs_off_event_loop(client, monkeypatch):
    import asyncio
    import app.web as web
    seen = {}
    real = web.read_xlsx_skus

    def spy(content):
        try:
            asyncio.get_running_loop()
            seen["on_loop"] = True
        except RuntimeError:
            seen["on_loop"] = False
        return real(content)

    monkeypatch.setattr(web, "read_xlsx_skus", spy)
    data = xlsx_bytes([["sku"], ["1"]])
    r = client.post("/jobs", data={"skus": ""}, files={"file": ("a.xlsx", data, XLSX_MIME)},
                    follow_redirects=False)
    assert r.status_code == 303
    assert seen == {"on_loop": False}


def test_api_has_top_level_counts(client, finished_job):
    body = client.get(f"/api/jobs/{finished_job}").json()
    assert body["counts"] == body["job"]["counts"]
    assert body["counts"]["ok"] == 2 and body["counts"]["err"] == 1


def test_header_delete_keeps_file_for_existing_jobs(client):
    client.post("/headers", files={"file": ("h.pdf", pdf_bytes(), "application/pdf")},
                data={"name": "Общая"}, follow_redirects=False)
    db = client.app.state.db
    header = db.list_headers()[0]
    r = client.post("/jobs", data={"skus": "111", "header_id": str(header["id"])}, follow_redirects=False)
    job_id = r.headers["location"].rsplit("/", 1)[1]
    assert client.post(f"/headers/{header['id']}/delete", follow_redirects=False).status_code == 303
    assert Path(header["pdf_path"]).is_file()
    assert db.job(job_id)["header_id"] == header["id"]
    assert "Общая" not in client.get("/").text
    r = client.post("/jobs", data={"skus": "111", "header_id": str(header["id"])})
    assert r.status_code == 400 and "Выбранная шапка не найдена" in r.text
    assert client.post(f"/headers/{header['id']}/delete").status_code == 404


def test_zip_stored_streamed_from_temp_file(client, finished_job):
    folder = client.app.state.worker.job_dir(finished_job)
    before = {p for p in folder.rglob("*")}
    r = client.get(f"/jobs/{finished_job}/zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    pdfs = [i for i in zf.infolist() if i.filename.endswith(".pdf")]
    assert pdfs and all(i.compress_type == zipfile.ZIP_STORED for i in pdfs)
    assert {p for p in folder.rglob("*")} == before  # временный архив удалён


def test_pdf_served_as_file(client, finished_job):
    r = client.get(f"/jobs/{finished_job}/pdf/111")
    assert r.status_code == 200 and "last-modified" in r.headers


def test_files_only_for_ok_items(client, finished_job):
    folder = client.app.state.worker.job_dir(finished_job)
    (folder / "pdf" / "333.pdf").write_bytes(pdf_bytes())   # остаток прошлой попытки
    assert client.get(f"/jobs/{finished_job}/pdf/333").status_code == 404
    names = zipfile.ZipFile(io.BytesIO(client.get(f"/jobs/{finished_job}/zip").content)).namelist()
    assert "pdf/333.pdf" not in names and "pdf/111.pdf" in names


def test_zip_and_xlsx_nothing_ready_russian_message(client):
    r = client.post("/jobs", data={"skus": "1"}, follow_redirects=False)
    for suffix in ("/zip", "/xlsx"):
        resp = client.get(r.headers["location"] + suffix)
        assert resp.status_code == 404
        assert "Готовых карточек пока нет" in resp.text
        assert resp.headers["content-type"].startswith("text/plain")


def test_health_reports_browser_launch_failure(client):
    client.app.state.worker.browser_ok = False
    r = client.get("/health")
    assert r.status_code == 503
    assert r.json() == {"status": "error", "worker": False, "browser": False}


def test_logging_configured_and_job_creation_logged(tmp_path, monkeypatch, caplog):
    import logging
    monkeypatch.setattr(logging.root, "handlers", [])
    monkeypatch.setattr(logging.root, "level", logging.WARNING)
    with TestClient(create_app(make_settings(tmp_path))) as c:
        assert logging.root.handlers and logging.root.level == logging.INFO
        fmt = logging.root.handlers[0].formatter._fmt
        assert "asctime" in fmt and "levelname" in fmt and "name" in fmt
        logging.root.addHandler(caplog.handler)
        r = c.post("/jobs", data={"skus": "111 222"}, follow_redirects=False)
    job_id = r.headers["location"].rsplit("/", 1)[1]
    assert f"job created id={job_id} ip=testclient n=2" in caplog.text


def test_dates_shown_with_utc_suffix(client):
    import re
    client.post("/jobs", data={"skus": "1"}, follow_redirects=False)
    client.post("/headers", files={"file": ("h.pdf", pdf_bytes(), "application/pdf")},
                data={"name": "x"}, follow_redirects=False)
    stamp = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC"
    assert re.search(stamp, client.get("/").text)
    assert re.search(stamp, client.get("/headers").text)
