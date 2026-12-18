import io
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from app import worker as worker_mod
from app.config import Settings
from app.core.product import FetchError
from app.db import Db
from app.worker import Worker


def jpeg(color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(buf, "JPEG")
    return buf.getvalue()


class FakeFetcher:
    def __init__(self, fail=None, log=None):
        self.fail = fail or {}
        self.started = False
        self.closed = False
        self.log = log if log is not None else []
        self.close_thread = None

    def start(self):
        self.started = True

    def close(self):
        self.closed = True
        self.close_thread = threading.get_ident()

    def fetch(self, code):
        self.log.append(code)
        if code in self.fail:
            raise self.fail[code]
        url = f"https://dns-shop.ru/i/{code}.jpg"
        return {"url": f"https://dns-shop.ru/product/{code}/", "name": f"Товар {code}", "brand": "B",
                "sku": code, "availability": "", "description": "d", "image": url, "images": [url],
                "characteristics": {"Цвет": "красный"},
                "documents": [{"title": "Инструкция", "url": "https://dns-shop.ru/d.pdf", "details": ""}],
                "code": code, "image_report": [{"url": url, "px": "40x30"}],
                "_image_bytes": {url: jpeg()}}


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", catalog_prefix="https://www.dns-shop.ru/catalog/i",
                    allowed_domain="dns-shop.ru", pause_min=0, pause_max=0, retention_days=30,
                    chromium_sandbox=True, browser_channel=None, max_download_mb=20,
                    max_image_pixels=40_000_000)


@pytest.fixture
def db(settings):
    return Db(settings.data_dir / "app.db")


@pytest.fixture
def fetchers():
    return []


@pytest.fixture
def worker_factory(db, settings, fetchers):
    def make(sleep=lambda s: None, fail=None, log=None):
        def factory():
            f = FakeFetcher(fail, log)
            fetchers.append(f)
            return f
        return Worker(db, settings, factory, sleep=sleep)
    return make


def run_until_idle(w):
    w.start()
    deadline = time.time() + 20
    while time.time() < deadline:
        if w.db.next_item() is None and not w.db._all("SELECT 1 FROM items WHERE status='run'"):
            break
        time.sleep(0.02)
    w.stop()


def test_two_jobs_processed_in_order_with_global_pause(db, worker_factory, settings):
    j1 = db.create_job(["1", "2"], "10.0.0.1", None)
    j2 = db.create_job(["3"], "10.0.0.2", None)
    sleeps, log = [], []
    run_until_idle(worker_factory(sleep=sleeps.append, log=log))
    assert [i["status"] for i in db.items(j1) + db.items(j2)] == ["ok"] * 3
    assert log == ["1", "2", "3"]
    assert len(sleeps) == 2
    assert (settings.data_dir / "jobs" / j1 / "pdf" / "1.pdf").exists()
    item = db.items(j1)[0]
    assert item["name"] == "Товар 1" and item["photos_found"] == 1 and item["photos_loaded"] == 1
    assert "Товар 1" in item["data_json"] and "_image_bytes" not in item["data_json"]
    assert db.job(j1)["state"] == "done"
    report = (settings.data_dir / "jobs" / j1 / "images_report.txt").read_text(encoding="utf-8")
    assert "40x30" in report


def test_pdf_failure_is_error_not_success(db, worker_factory, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("не получилось\nвторая строка")
    monkeypatch.setattr(worker_mod, "save_product_pdf", boom)
    j = db.create_job(["1"], "ip", None)
    run_until_idle(worker_factory())
    item = db.items(j)[0]
    assert item["status"] == "err" and item["message"] == "не получилось"


def test_fetch_error_message_kept_short(db, worker_factory, settings):
    j = db.create_job(["1", "2"], "ip", None)
    run_until_idle(worker_factory(fail={"1": FetchError("Сайт отклонил запрос (HTTP 403)")}))
    items = db.items(j)
    assert items[0]["status"] == "err"
    assert items[0]["message"] == "Сайт отклонил запрос (HTTP 403)"
    assert items[1]["status"] == "ok"
    errors = (settings.data_dir / "jobs" / j / "errors.txt").read_text(encoding="utf-8")
    assert errors.strip() == "1\tСайт отклонил запрос (HTTP 403)"


def test_errors_file_removed_after_retry_success(db, worker_factory, settings):
    j = db.create_job(["1"], "ip", None)
    run_until_idle(worker_factory(fail={"1": FetchError("x")}))
    assert (settings.data_dir / "jobs" / j / "errors.txt").exists()
    db.retry_failed(j)
    run_until_idle(worker_factory())
    assert db.items(j)[0]["status"] == "ok"
    assert not (settings.data_dir / "jobs" / j / "errors.txt").exists()


def test_running_items_resumed_after_restart(db, worker_factory):
    j = db.create_job(["1"], "ip", None)
    db.set_item(j, 0, status="run")
    assert db.job(j)["state"] == "running"
    run_until_idle(worker_factory())   # start() делает reset_running
    assert db.items(j)[0]["status"] == "ok"


def test_reset_running(db):
    j = db.create_job(["1"], "ip", None)
    db.set_item(j, 0, status="run")
    db.reset_running()
    assert db.items(j)[0]["status"] == "wait"


def test_stop_and_retry(db):
    j = db.create_job(["1", "2"], "ip", None)
    db.stop_job(j)
    assert {i["status"] for i in db.items(j)} == {"stopped"}
    assert db.job(j)["state"] == "stopped"
    db.set_item(j, 0, status="err", message="m")
    assert db.retry_failed(j) == 2
    assert db.items(j)[0]["message"] == ""
    assert db.job(j)["state"] == "queued"


def test_stop_does_not_touch_running(db):
    j = db.create_job(["1", "2"], "ip", None)
    db.set_item(j, 0, status="run")
    db.stop_job(j)
    assert [i["status"] for i in db.items(j)] == ["run", "stopped"]


def test_job_counts_and_list(db):
    a = db.create_job(["1", "2"], "ip", None)
    b = db.create_job(["3"], "ip", None)
    db.set_item(a, 0, status="ok")
    assert db.job(a)["counts"] == {"wait": 1, "run": 0, "ok": 1, "err": 0, "stopped": 0}
    assert [j["id"] for j in db.list_jobs()] == [b, a]
    assert db.job("nope") is None


def test_retention_removes_files(db, worker_factory, settings):
    old = db.create_job(["1"], "ip", None)
    new = db.create_job(["2"], "ip", None)
    for j in (old, new):
        (settings.data_dir / "jobs" / j).mkdir(parents=True)
    past = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    db._exec("UPDATE jobs SET created_at=? WHERE id=?", (past, old))
    w = worker_factory()
    w.cleanup()
    assert db.job(old) is None and db.items(old) == []
    assert not (settings.data_dir / "jobs" / old).exists()
    assert db.job(new) is not None and (settings.data_dir / "jobs" / new).exists()


def test_fetcher_restarted_after_three_consecutive_errors(db, worker_factory, fetchers):
    db.create_job(["1", "2", "3", "4"], "ip", None)
    err = FetchError("плохо")
    run_until_idle(worker_factory(fail={"1": err, "2": err, "3": err}))
    assert len(fetchers) == 2
    assert fetchers[0].closed


def test_header_missing_file_is_error(db, worker_factory, settings):
    h = db.add_header("шапка", settings.data_dir / "headers" / "nope.pdf")
    j = db.create_job(["1"], "ip", h)
    run_until_idle(worker_factory())
    item = db.items(j)[0]
    assert item["status"] == "err" and item["message"] == "Файл шапки не найден"


def test_header_used(db, worker_factory, settings, monkeypatch):
    path = settings.data_dir / "headers" / "h.pdf"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"%PDF")
    seen = {}
    def fake(info, p, pictures, header_pdf, *a, **k):
        seen["header"] = header_pdf
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    monkeypatch.setattr(worker_mod, "save_product_pdf", fake)
    j = db.create_job(["1"], "ip", db.add_header("h", path))
    run_until_idle(worker_factory())
    assert db.items(j)[0]["status"] == "ok" and seen["header"] == path


def test_headers_crud(db):
    h = db.add_header("a", "/x/a.pdf")
    assert db.get_header(h)["name"] == "a" and len(db.list_headers()) == 1
    db.delete_header(h)
    assert db.get_header(h) is None


def test_fetcher_closed_on_stop(db, worker_factory, fetchers):
    db.create_job(["1"], "ip", None)
    run_until_idle(worker_factory())
    assert fetchers[0].closed


def test_fetcher_closed_in_worker_thread(db, worker_factory, fetchers):
    db.create_job(["1"], "ip", None)
    w = worker_factory()
    run_until_idle(w)
    assert fetchers[0].closed
    assert fetchers[0].close_thread != threading.get_ident()
    assert fetchers[0].close_thread is not None


def test_photos_found_counts_urls_not_loaded(db, worker_factory):
    j = db.create_job(["1"], "ip", None)

    class TwoUrls(FakeFetcher):
        def fetch(self, code):
            info = super().fetch(code)
            bad = "https://dns-shop.ru/i/bad.jpg"
            info["images"] = info["images"] + [bad]
            info["_image_bytes"][bad] = "HTTP 404"
            return info

    w = Worker(db, worker_factory().s, TwoUrls, sleep=lambda s: None)
    run_until_idle(w)
    item = db.items(j)[0]
    assert item["status"] == "ok"
    assert (item["photos_found"], item["photos_loaded"]) == (2, 1)


def test_claim_next_is_atomic_and_respects_stop(db):
    j = db.create_job(["1", "2"], "ip", None)
    item = db.claim_next()
    assert item["pos"] == 0 and item["status"] == "run"
    assert db.items(j)[0]["status"] == "run"
    db.stop_job(j)
    assert db.claim_next() is None
    assert [i["status"] for i in db.items(j)] == ["run", "stopped"]


def _header_file(settings, name="hh"):
    folder = settings.data_dir / "headers" / name
    folder.mkdir(parents=True)
    path = folder / "h.pdf"
    path.write_bytes(b"%PDF")
    return path


def test_header_soft_delete_keeps_jobs(db, settings):
    path = _header_file(settings)
    h = db.add_header("h", path)
    j = db.create_job(["1"], "ip", h)
    db.delete_header(h)
    assert db.list_headers() == []
    assert db.get_header(h) is None
    assert db.get_header(h, include_deleted=True)["pdf_path"] == str(path)
    assert db.job(j)["header_id"] == h


def test_headers_migration_adds_deleted_column(settings):
    import sqlite3
    path = settings.data_dir / "old.db"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE headers(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
                 "pdf_path TEXT NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO headers(name, pdf_path, created_at) VALUES('a', '/x.pdf', 't')")
    conn.commit()
    conn.close()
    db = Db(path)
    assert [h["name"] for h in db.list_headers()] == ["a"]
    db.delete_header(db.list_headers()[0]["id"])
    assert db.list_headers() == []


def test_deleted_header_still_used_by_existing_job(db, worker_factory, settings, monkeypatch):
    path = _header_file(settings)
    seen = {}

    def fake(info, p, pictures, header_pdf, *a, **k):
        seen["header"] = header_pdf
        p.write_bytes(b"x")
    monkeypatch.setattr(worker_mod, "save_product_pdf", fake)
    h = db.add_header("h", path)
    j = db.create_job(["1"], "ip", h)
    db.delete_header(h)
    run_until_idle(worker_factory())
    assert db.items(j)[0]["status"] == "ok" and seen["header"] == path


def test_cleanup_removes_deleted_header_folder_only_when_unreferenced(db, worker_factory, settings):
    path = _header_file(settings)
    h = db.add_header("h", path)
    j = db.create_job(["1"], "ip", h)
    db.delete_header(h)
    w = worker_factory()
    w.cleanup()
    assert path.parent.exists()
    past = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    db._exec("UPDATE jobs SET created_at=? WHERE id=?", (past, j))
    w.cleanup()
    assert db.job(j) is None
    assert not path.parent.exists()
    assert db.get_header(h, include_deleted=True) is None


def test_cleanup_keeps_active_header_folder(db, worker_factory, settings):
    path = _header_file(settings)
    db.add_header("h", path)
    worker_factory().cleanup()
    assert path.exists()


def test_failed_pdf_leaves_no_partial_file(db, worker_factory, settings, monkeypatch):
    def partial(info, p, *a, **k):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-partial")
        raise RuntimeError("сбой сборки")
    monkeypatch.setattr(worker_mod, "save_product_pdf", partial)
    j = db.create_job(["1"], "ip", None)
    run_until_idle(worker_factory())
    assert db.items(j)[0]["status"] == "err"
    pdf_dir = settings.data_dir / "jobs" / j / "pdf"
    assert not pdf_dir.exists() or list(pdf_dir.iterdir()) == []


def test_failed_rebuild_keeps_previous_pdf(db, worker_factory, settings, monkeypatch):
    j = db.create_job(["1"], "ip", None)
    run_until_idle(worker_factory())
    final = settings.data_dir / "jobs" / j / "pdf" / "1.pdf"
    good = final.read_bytes()

    def partial(info, p, *a, **k):
        p.write_bytes(b"broken")
        raise RuntimeError("сбой сборки")
    monkeypatch.setattr(worker_mod, "save_product_pdf", partial)
    db.set_item(j, 0, status="err")
    db.retry_failed(j)
    run_until_idle(worker_factory())
    assert final.read_bytes() == good
    assert sorted(p.name for p in final.parent.iterdir()) == ["1.pdf"]


def test_job_with_purged_header_fails_clearly(db, worker_factory):
    j = db.create_job(["1"], "ip", None)
    db._exec("PRAGMA foreign_keys=OFF")
    db._exec("UPDATE jobs SET header_id=999 WHERE id=?", (j,))
    run_until_idle(worker_factory())
    item = db.items(j)[0]
    assert item["status"] == "err" and item["message"] == "Файл шапки не найден"


def _run_until_sleeps(w, n):
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= n:
            w._stop = True
    w.sleep = fake_sleep
    w.start()
    w._thread.join(timeout=10)
    assert not w._thread.is_alive()
    return sleeps


def test_persistent_loop_error_backs_off(db, worker_factory, monkeypatch):
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("БД недоступна")
    monkeypatch.setattr(db, "next_item", broken)
    w = worker_factory()
    w.cleanup = lambda: None
    w.wake()
    sleeps = _run_until_sleeps(w, 7)
    assert sleeps == [1, 2, 4, 8, 16, 30, 30]
    assert len(calls) == 7
    assert not w._wake.is_set()


def test_browser_launch_failure_backs_off_without_failing_items(db, settings, fetchers):
    class Broken(FakeFetcher):
        def start(self):
            raise RuntimeError("Executable doesn't exist")

    def factory():
        f = Broken()
        fetchers.append(f)
        return f
    j = db.create_job(["1", "2"], "ip", None)
    w = Worker(db, settings, factory)
    assert w.browser_ok
    sleeps = _run_until_sleeps(w, 3)
    assert sleeps == [1, 2, 4]
    assert [i["status"] for i in db.items(j)] == ["wait", "wait"]
    assert w.browser_ok is False and "Executable" in w.browser_error


def test_browser_ok_after_successful_launch(db, worker_factory):
    db.create_job(["1"], "ip", None)
    w = worker_factory()
    w.browser_ok = False
    run_until_idle(w)
    assert w.browser_ok is True


def test_default_sleep_interrupted_by_stop(db, settings):
    w = Worker(db, settings, FakeFetcher)
    t = threading.Thread(target=w.sleep, args=(30,))
    started = time.monotonic()
    t.start()
    w.stop()
    t.join(timeout=5)
    assert not t.is_alive() and time.monotonic() - started < 5
