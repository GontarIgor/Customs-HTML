"""Фоновый поток: одна общая очередь, один браузер, общая пауза."""
import json
import logging
import os
import random
import shutil
import tempfile
import threading
import time
from pathlib import Path

from app.core.images import prepare_pictures
from app.core.pdf import save_product_pdf
from app.core.sku import safe_filename

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_ERRORS = 3
CLEANUP_INTERVAL = 3600
BACKOFF_START = 1
BACKOFF_MAX = 30
HEADER_MISSING = "Файл шапки не найден"


def short_message(error) -> str:
    text = str(error).strip() or error.__class__.__name__
    return text.splitlines()[0][:200]


class Worker:
    def __init__(self, db, s, fetcher_factory, sleep=None):
        self.db = db
        self.s = s
        self.fetcher_factory = fetcher_factory
        self._stopped = threading.Event()
        self.sleep = sleep or self._interruptible_sleep
        self._backoff = 0
        # Итог последнего запуска браузера (для /health).
        self.browser_ok = True
        self.browser_error = ""
        self._fetcher = None
        self._wake = threading.Event()
        self._stop = False
        self._thread = None
        self._fetched_before = False
        self._last_fetch_end = 0.0
        self._consecutive_errors = 0
        self._last_cleanup = 0.0

    # --- управление потоком
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.db.reset_running()
        self._stop = False
        self._stopped.clear()
        self._thread = threading.Thread(target=self._loop, name="worker", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop = True
        self._stopped.set()
        self._wake.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=30)

    def _loop(self) -> None:
        try:
            self._run_loop()
        finally:
            self._close_fetcher()  # в том же потоке, где браузер был создан

    def _run_loop(self) -> None:
        while not self._stop:
            try:
                if time.monotonic() - self._last_cleanup >= CLEANUP_INTERVAL or not self._last_cleanup:
                    self._last_cleanup = time.monotonic()
                    self.cleanup()
                if self.db.next_item() is None:
                    self._backoff = 0
                    self._wake.wait(1)
                    self._wake.clear()
                    continue
                # Браузер запускается до взятия строки: при сбое запуска строки не портятся.
                self._get_fetcher()
                item = self.db.claim_next()
                if item is not None:
                    self._process(item)
                self._backoff = 0
            except Exception:
                log.exception("Ошибка в цикле обработчика")
                self._wake.clear()
                self._backoff = min(BACKOFF_MAX, self._backoff * 2 or BACKOFF_START)
                self.sleep(self._backoff)

    def _interruptible_sleep(self, seconds: float) -> None:
        self._stopped.wait(seconds)

    # --- хранение
    def cleanup(self) -> None:
        for job_id in self.db.delete_jobs_older(self.s.retention_days):
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
        # Папка удалённой шапки стирается, только когда на неё не ссылается ни одно задание.
        base = (Path(self.s.data_dir) / "headers").resolve()
        for header in self.db.unused_deleted_headers():
            folder = Path(header["pdf_path"]).resolve().parent
            if folder.parent == base:
                shutil.rmtree(folder, ignore_errors=True)
            self.db.purge_header(header["id"])

    def job_dir(self, job_id: str) -> Path:
        return Path(self.s.data_dir) / "jobs" / job_id

    # --- обработка
    def _close_fetcher(self) -> None:
        fetcher, self._fetcher = self._fetcher, None
        if fetcher is not None:
            try:
                fetcher.close()
            except Exception:
                log.exception("Не удалось закрыть браузер")

    def _get_fetcher(self):
        if self._fetcher is None:
            fetcher = self.fetcher_factory()
            try:
                fetcher.start()
            except Exception as error:
                self.browser_ok = False
                self.browser_error = short_message(error)
                log.error("Не удалось запустить браузер: %s", self.browser_error)
                try:
                    fetcher.close()
                except Exception:
                    pass
                raise
            self._fetcher = fetcher
            self.browser_ok = True
            self.browser_error = ""
        return self._fetcher

    def _pause(self) -> None:
        if self._fetched_before:
            wanted = random.uniform(self.s.pause_min, self.s.pause_max)
            self.sleep(max(0.0, wanted - (time.monotonic() - self._last_fetch_end)))

    def _process(self, item: dict) -> None:
        job_id, pos, sku = item["job_id"], item["pos"], item["sku"]
        failed = False
        try:
            fields = self._build(job_id, sku)
            self.db.set_item(job_id, pos, status="ok", message="", **fields)
        except Exception as error:
            failed = True
            log.warning("Товар %s (задание %s): %s", sku, job_id, error)
            self.db.set_item(job_id, pos, status="err", message=short_message(error))
        self._consecutive_errors = self._consecutive_errors + 1 if failed else 0
        if self._consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
            log.warning("%d ошибок подряд — перезапуск браузера", self._consecutive_errors)
            self._consecutive_errors = 0
            self._close_fetcher()
        try:
            self._write_reports(job_id)
        except Exception:
            log.exception("Не удалось записать отчёты задания %s", job_id)

    def _build(self, job_id: str, sku: str) -> dict:
        header_pdf = None
        job = self.db.job(job_id)
        if job and job["header_id"] is not None:
            header = self.db.get_header(job["header_id"], include_deleted=True)
            header_pdf = Path(header["pdf_path"]) if header else None
            if header_pdf is None or not header_pdf.is_file():
                raise RuntimeError(HEADER_MISSING)

        fetcher = self._get_fetcher()
        self._pause()
        self._fetched_before = True
        try:
            info = fetcher.fetch(sku)
        finally:
            self._last_fetch_end = time.monotonic()

        raw = info.get("_image_bytes") or {}
        images, errors, _dups = prepare_pictures(raw, info.get("images") or [], self.s.max_image_pixels)
        report = list(info.get("image_report") or []) + errors
        self._save_images_report(job_id, sku, report)
        self._save_pdf_atomic(info, self.job_dir(job_id) / "pdf" / f"{safe_filename(sku)}.pdf",
                              images, header_pdf)
        public = {k: v for k, v in info.items() if not str(k).startswith("_")}
        return {
            "name": info.get("name") or "",
            "photos_found": len(info.get("images") or []),
            "photos_loaded": len(images),
            "docs_json": json.dumps(info.get("documents") or [], ensure_ascii=False),
            "data_json": json.dumps(public, ensure_ascii=False),
        }

    @staticmethod
    def _save_pdf_atomic(info, path: Path, images, header_pdf) -> None:
        """Собирает PDF во временный файл (с точкой — не попадёт в ZIP) и только потом подменяет."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".pdf", dir=path.parent)
        os.close(fd)
        temp = Path(name)
        try:
            save_product_pdf(info, temp, images, header_pdf)
            os.replace(temp, path)
        except BaseException:
            temp.unlink(missing_ok=True)
            temp.with_suffix(".tmp.pdf").unlink(missing_ok=True)  # остаток stamp_header
            raise

    # --- отчёты
    def _save_images_report(self, job_id: str, sku: str, report: list) -> None:
        """Отчёт по фото всего задания: блок на каждый SKU, перезаписывается по текущему состоянию."""
        folder = self.job_dir(job_id)
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / f".images_{safe_filename(sku)}.txt"
        lines = []
        for row in report:
            detail = row.get("px") or row.get("error") or ""
            lines.append(f"{sku}\t{row.get('url', '')}\t{detail}")
        part.write_text("\n".join(lines), encoding="utf-8")

    def _write_reports(self, job_id: str) -> None:
        folder = self.job_dir(job_id)
        folder.mkdir(parents=True, exist_ok=True)
        errors = [f"{i['sku']}\t{i['message']}" for i in self.db.items(job_id) if i["status"] == "err"]
        errors_file = folder / "errors.txt"
        if errors:
            errors_file.write_text("\n".join(errors) + "\n", encoding="utf-8")
        else:
            errors_file.unlink(missing_ok=True)
        parts = sorted(folder.glob(".images_*.txt"))
        text = "\n".join(p.read_text(encoding="utf-8") for p in parts if p.stat().st_size)
        (folder / "images_report.txt").write_text(text + ("\n" if text else ""), encoding="utf-8")
