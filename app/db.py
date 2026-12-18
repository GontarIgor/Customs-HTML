"""SQLite: задания, строки очереди, шапки."""
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS headers(
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
    pdf_path TEXT NOT NULL, created_at TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS jobs(
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, client_ip TEXT,
    header_id INTEGER REFERENCES headers(id), status TEXT NOT NULL DEFAULT 'active');
CREATE TABLE IF NOT EXISTS items(
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL, sku TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'wait',
    message TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
    photos_found INTEGER NOT NULL DEFAULT 0, photos_loaded INTEGER NOT NULL DEFAULT 0,
    docs_json TEXT NOT NULL DEFAULT '[]', data_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(job_id, pos));
CREATE INDEX IF NOT EXISTS items_status ON items(status);
"""

ITEM_FIELDS = {"status", "message", "name", "photos_found", "photos_loaded", "docs_json", "data_json"}
STATUSES = ("wait", "run", "ok", "err", "stopped")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Db:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(headers)")}
            if "deleted" not in columns:  # БД предыдущей версии
                self._conn.execute("ALTER TABLE headers ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- внутреннее
    def _all(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._all(sql, args)
        return rows[0] if rows else None

    def _exec(self, sql, args=()):
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    # --- задания
    def create_job(self, skus, client_ip, header_id) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._conn.execute(
                "INSERT INTO jobs(id, created_at, client_ip, header_id) VALUES(?,?,?,?)",
                (job_id, now_iso(), client_ip, header_id))
            self._conn.executemany(
                "INSERT INTO items(job_id, pos, sku) VALUES(?,?,?)",
                [(job_id, pos, sku) for pos, sku in enumerate(skus)])
            self._conn.commit()
        return job_id

    def _counts(self, job_id) -> dict:
        counts = dict.fromkeys(STATUSES, 0)
        for row in self._all("SELECT status, COUNT(*) n FROM items WHERE job_id=? GROUP BY status", (job_id,)):
            counts[row["status"]] = row["n"]
        return counts

    @staticmethod
    def _state(counts) -> str:
        if counts["run"]:
            return "running"
        if counts["wait"]:
            return "queued"
        if counts["stopped"]:
            return "stopped"
        return "done"

    def _decorate(self, job):
        job["counts"] = self._counts(job["id"])
        job["state"] = self._state(job["counts"])
        return job

    def job(self, job_id):
        job = self._one("SELECT * FROM jobs WHERE id=?", (job_id,))
        return self._decorate(job) if job else None

    def list_jobs(self, limit=50) -> list[dict]:
        rows = self._all("SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))
        return [self._decorate(r) for r in rows]

    def items(self, job_id) -> list[dict]:
        return self._all("SELECT * FROM items WHERE job_id=? ORDER BY pos", (job_id,))

    def next_item(self):
        return self._one(
            "SELECT i.* FROM items i JOIN jobs j ON j.id=i.job_id WHERE i.status='wait' "
            "ORDER BY j.created_at, j.rowid, i.pos LIMIT 1")

    def claim_next(self):
        """Атомарно берёт старейшую строку wait и ставит ей run."""
        with self._lock:
            row = self._conn.execute(
                "SELECT i.* FROM items i JOIN jobs j ON j.id=i.job_id WHERE i.status='wait' "
                "ORDER BY j.created_at, j.rowid, i.pos LIMIT 1").fetchone()
            if row is None:
                return None
            cur = self._conn.execute(
                "UPDATE items SET status='run', message='' WHERE job_id=? AND pos=? AND status='wait'",
                (row["job_id"], row["pos"]))
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            item = dict(row)
            item["status"] = "run"
            item["message"] = ""
            return item

    def set_item(self, job_id: str, pos: int, **fields) -> None:
        bad = set(fields) - ITEM_FIELDS
        if bad:
            raise ValueError(f"неизвестные поля: {sorted(bad)}")
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE items SET {cols} WHERE job_id=? AND pos=?",
                   (*fields.values(), job_id, pos))

    def stop_job(self, job_id) -> None:
        self._exec("UPDATE items SET status='stopped' WHERE job_id=? AND status='wait'", (job_id,))

    def retry_failed(self, job_id) -> int:
        cur = self._exec(
            "UPDATE items SET status='wait', message='' WHERE job_id=? AND status IN ('err','stopped')",
            (job_id,))
        return cur.rowcount

    def reset_running(self) -> None:
        self._exec("UPDATE items SET status='wait' WHERE status='run'")

    def delete_jobs_older(self, days) -> list[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        ids = [r["id"] for r in self._all("SELECT id FROM jobs WHERE created_at < ?", (cutoff,))]
        with self._lock:
            for job_id in ids:
                self._conn.execute("DELETE FROM items WHERE job_id=?", (job_id,))
                self._conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            self._conn.commit()
        return ids

    # --- шапки
    def add_header(self, name, pdf_path) -> int:
        cur = self._exec("INSERT INTO headers(name, pdf_path, created_at) VALUES(?,?,?)",
                         (name, str(pdf_path), now_iso()))
        return cur.lastrowid

    def list_headers(self) -> list[dict]:
        return self._all("SELECT * FROM headers WHERE deleted=0 ORDER BY id DESC")

    def get_header(self, header_id, include_deleted=False):
        sql = "SELECT * FROM headers WHERE id=?" + ("" if include_deleted else " AND deleted=0")
        return self._one(sql, (header_id,))

    def delete_header(self, header_id) -> None:
        """Мягкое удаление: существующие задания продолжают использовать шапку."""
        self._exec("UPDATE headers SET deleted=1 WHERE id=?", (header_id,))

    def unused_deleted_headers(self) -> list[dict]:
        return self._all(
            "SELECT * FROM headers h WHERE deleted=1 "
            "AND NOT EXISTS(SELECT 1 FROM jobs j WHERE j.header_id=h.id)")

    def purge_header(self, header_id) -> None:
        self._exec("DELETE FROM headers WHERE id=? AND deleted=1 "
                   "AND NOT EXISTS(SELECT 1 FROM jobs WHERE header_id=?)", (header_id, header_id))
