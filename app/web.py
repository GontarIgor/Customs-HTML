"""FastAPI: страницы и JSON."""
import io
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, Response)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openpyxl import load_workbook

from app.config import Settings, load_settings
from app.core.export import save_products_xlsx
from app.core.header import HeaderError, prepare_header
from app.core.product import ProductFetcher
from app.core.sku import parse_sku_list, safe_filename
from app.db import Db
from app.worker import Worker

BASE = Path(__file__).parent
JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")
MAX_HEADER_BYTES = 10 * 1024 * 1024
MAX_XLSX_BYTES = 5 * 1024 * 1024
MAX_XLSX_ROWS = 5000
HEADER_EXTENSIONS = {".pdf", ".docx", ".doc", ".odt", ".rtf"}
SKU_COLUMNS = {"sku", "code", "код", "код товара"}
MAX_SKIPPED = 20
NOTHING_READY = "Готовых карточек пока нет: дождитесь, когда хотя бы один товар будет в статусе «Готово»."

templates = Jinja2Templates(directory=str(BASE / "templates"))
log = logging.getLogger(__name__)
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)


class UserError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def read_xlsx_skus(content: bytes) -> str:
    """Возвращает текст со значениями столбца SKU (по одному в строке)."""
    if len(content) > MAX_XLSX_BYTES:
        raise UserError("Файл Excel слишком большой (максимум 5 МБ).")
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = workbook.worksheets[0]
        rows = sheet.iter_rows(values_only=True)
        first = next(rows, None)
        column = None
        for idx, value in enumerate(first or ()):
            if _cell_text(value).lower() in SKU_COLUMNS:
                column = idx
                break
        if column is None:
            raise UserError("В первой строке Excel нужен заголовок столбца: SKU, code, код или код товара.")
        values = []
        for count, row in enumerate(rows, start=1):
            if count > MAX_XLSX_ROWS:
                raise UserError("В файле Excel больше 5000 строк.")
            if column < len(row):
                text = _cell_text(row[column])
                if text:
                    values.append(text)
        workbook.close()
        return "\n".join(values)
    except UserError:
        raise
    except Exception:
        raise UserError("Не удалось прочитать файл Excel: нужен корректный файл .xlsx.")


async def read_limited(upload: UploadFile, limit: int, message: str) -> bytes:
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise UserError(message)
    return data


def safe_upload_name(name: str) -> str:
    name = Path((name or "").replace("\\", "/")).name
    name = re.sub(r"[^\w.\- ]", "_", name).strip(" .")
    return name or "header"


def valid_job_id(job_id: str) -> str:
    if not JOB_ID_RE.fullmatch(job_id):
        raise HTTPException(404)
    return job_id


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging()
        s = settings or load_settings()
        s.data_dir = Path(s.data_dir)
        s.data_dir.mkdir(parents=True, exist_ok=True)
        db = Db(s.data_dir / "app.db")
        worker = Worker(db, s, lambda: ProductFetcher(s))
        app.state.settings, app.state.db, app.state.worker = s, db, worker
        if s.worker_enabled:
            worker.start()
        try:
            yield
        finally:
            worker.stop()
            db.close()

    app = FastAPI(lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

    def render(request, template, status=200, **ctx):
        return templates.TemplateResponse(request, template, ctx, status_code=status)

    def get_job(request: Request, job_id: str) -> dict:
        valid_job_id(job_id)
        job = request.app.state.db.job(job_id)
        if job is None:
            raise HTTPException(404)
        return job

    def index_page(request, error=None, status=200, skus=""):
        db = request.app.state.db
        return render(request, "index.html", status, error=error, skus=skus,
                      headers=db.list_headers(), jobs=db.list_jobs(50))

    # --- здоровье
    @app.get("/health")
    def health(request: Request):
        worker = request.app.state.worker
        thread = getattr(worker, "_thread", None)
        alive = bool(request.app.state.settings.worker_enabled and thread and thread.is_alive())
        browser = bool(getattr(worker, "browser_ok", True))  # False — последний запуск браузера не удался
        if not browser:
            return JSONResponse({"status": "error", "worker": alive, "browser": False}, status_code=503)
        return {"status": "ok", "worker": alive, "browser": True}

    # --- главная и создание задания
    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return index_page(request)

    @app.post("/jobs")
    async def create_job(request: Request, skus: str = Form(""), header_id: str = Form(""),
                         file: UploadFile | None = None):
        state = request.app.state
        try:
            text = skus or ""
            if file is not None and file.filename:
                content = await read_limited(file, MAX_XLSX_BYTES, "Файл Excel слишком большой (максимум 5 МБ).")
                if content:
                    if not file.filename.lower().endswith(".xlsx"):
                        raise UserError("Поддерживается только формат .xlsx.")
                    text += "\n" + await run_in_threadpool(read_xlsx_skus, content)
        except UserError as error:
            return index_page(request, error.message, 400, skus)
        valid, invalid = parse_sku_list(text)
        if not valid:
            msg = "Не найдено ни одного SKU."
            if invalid:
                msg += " Недопустимые значения: " + ", ".join(invalid[:MAX_SKIPPED])
            return index_page(request, msg, 400, skus)
        hid = None
        if header_id.strip():
            if not header_id.strip().isdigit() or state.db.get_header(int(header_id)) is None:
                return index_page(request, "Выбранная шапка не найдена.", 400, skus)
            hid = int(header_id)
        ip = request.client.host if request.client else ""
        job_id = state.db.create_job(valid, ip, hid)
        log.info("job created id=%s ip=%s n=%d", job_id, ip, len(valid))
        state.worker.wake()
        url = f"/jobs/{job_id}"
        if invalid:
            from urllib.parse import quote
            url += "?skipped=" + quote(",".join(invalid[:MAX_SKIPPED]), safe=",")
        return RedirectResponse(url, status_code=303)

    # --- страница и API задания
    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_page(request: Request, job_id: str, skipped: str = ""):
        job = get_job(request, job_id)
        skipped_list = [x[:40] for x in skipped.split(",") if x][:MAX_SKIPPED]
        return render(request, "job.html", job=job, skipped=skipped_list,
                      allow_http=request.app.state.settings.allow_http)

    @app.get("/api/jobs/{job_id}")
    def job_api(request: Request, job_id: str):
        job = get_job(request, job_id)
        state = request.app.state
        pdf_dir = state.worker.job_dir(job_id) / "pdf"
        items = []
        for row in state.db.items(job_id):
            try:
                docs = json.loads(row["docs_json"] or "[]")
            except ValueError:
                docs = []
            docs = [{"title": str(d.get("title", "")), "url": str(d.get("url", "")),
                     "details": str(d.get("details", ""))} for d in docs if isinstance(d, dict)]
            pdf = None
            if row["status"] == "ok" and (pdf_dir / f"{safe_filename(row['sku'])}.pdf").is_file():
                pdf = f"/jobs/{job_id}/pdf/{row['sku']}"
            items.append({"sku": row["sku"], "status": row["status"], "message": row["message"],
                          "name": row["name"], "photos_found": row["photos_found"],
                          "photos_loaded": row["photos_loaded"], "docs": docs, "pdf": pdf})
        public = {k: job[k] for k in ("id", "created_at", "client_ip", "header_id", "state", "counts")}
        return JSONResponse({"job": public, "items": items, "counts": job["counts"]})

    @app.post("/jobs/{job_id}/stop")
    def stop(request: Request, job_id: str):
        get_job(request, job_id)
        request.app.state.db.stop_job(job_id)
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)

    @app.post("/jobs/{job_id}/retry")
    def retry(request: Request, job_id: str):
        get_job(request, job_id)
        if request.app.state.db.retry_failed(job_id):
            request.app.state.worker.wake()
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)

    # --- файлы
    def ok_skus(state, job_id) -> list[str]:
        return [i["sku"] for i in state.db.items(job_id) if i["status"] == "ok"]

    def nothing_ready():
        return PlainTextResponse(NOTHING_READY, status_code=404)

    @app.get("/jobs/{job_id}/pdf/{sku:path}")
    def pdf(request: Request, job_id: str, sku: str):
        get_job(request, job_id)
        state = request.app.state
        if sku not in ok_skus(state, job_id):
            raise HTTPException(404)
        pdf_dir = (state.worker.job_dir(job_id) / "pdf").resolve()
        path = (pdf_dir / f"{safe_filename(sku)}.pdf").resolve()
        if path.parent != pdf_dir or not path.is_file():
            raise HTTPException(404)
        name = f"{safe_filename(sku)}.pdf"
        return FileResponse(path, media_type="application/pdf",
                            headers={"Content-Disposition": f'inline; filename="{name}"'})

    @app.get("/jobs/{job_id}/zip")
    def zip_all(request: Request, job_id: str):
        get_job(request, job_id)
        state = request.app.state
        folder = state.worker.job_dir(job_id)
        pdf_dir = folder / "pdf"
        files = []
        for sku in ok_skus(state, job_id):
            path = pdf_dir / f"{safe_filename(sku)}.pdf"
            if path.is_file():
                files.append((path, f"pdf/{path.name}", zipfile.ZIP_STORED))
        if not files:
            return nothing_ready()
        for extra in ("errors.txt", "images_report.txt"):
            if (folder / extra).is_file():
                files.append((folder / extra, extra, zipfile.ZIP_DEFLATED))
        fd, name = tempfile.mkstemp(prefix=".cards-", suffix=".zip", dir=folder)
        os.close(fd)
        try:
            with zipfile.ZipFile(name, "w") as zf:
                for path, arcname, method in files:
                    zf.write(path, arcname, compress_type=method)
        except BaseException:
            os.unlink(name)
            raise
        return FileResponse(
            name, media_type="application/zip", filename=f"cards_{job_id}.zip",
            background=BackgroundTask(os.unlink, name))

    @app.get("/jobs/{job_id}/xlsx")
    def xlsx(request: Request, job_id: str):
        get_job(request, job_id)
        products = []
        for row in request.app.state.db.items(job_id):
            if row["status"] != "ok":
                continue
            try:
                data = json.loads(row["data_json"] or "{}")
            except ValueError:
                continue
            if isinstance(data, dict) and data:
                products.append(data)
        if not products:
            return nothing_ready()
        with tempfile.TemporaryDirectory() as tmp:
            path = save_products_xlsx(products, Path(tmp) / "products.xlsx")
            content = path.read_bytes()
        return Response(
            content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="products_{job_id}.xlsx"'})

    # --- шапки
    def headers_page(request, error=None, status=200, name=""):
        return render(request, "headers.html", status, error=error, name=name,
                      headers=request.app.state.db.list_headers())

    @app.get("/headers", response_class=HTMLResponse)
    def headers(request: Request):
        return headers_page(request)

    @app.post("/headers")
    async def add_header(request: Request, name: str = Form(""), file: UploadFile | None = None):
        state = request.app.state
        name = name.strip()
        if not name:
            return headers_page(request, "Укажите название шапки.", 400)
        if file is None or not file.filename:
            return headers_page(request, "Выберите файл шапки.", 400, name)
        if Path(file.filename).suffix.lower() not in HEADER_EXTENSIONS:
            return headers_page(request, "Поддерживаются файлы .pdf, .docx, .doc, .odt, .rtf.", 400, name)
        try:
            content = await read_limited(file, MAX_HEADER_BYTES, "Файл шапки слишком большой (максимум 10 МБ).")
        except UserError as error:
            return headers_page(request, error.message, 400, name)
        folder = Path(state.settings.data_dir) / "headers" / uuid.uuid4().hex[:12]
        folder.mkdir(parents=True)
        src = folder / safe_upload_name(file.filename)
        try:
            src.write_bytes(content)
            pdf_path = await run_in_threadpool(prepare_header, src, folder)
        except HeaderError as error:
            shutil.rmtree(folder, ignore_errors=True)
            return headers_page(request, str(error), 400, name)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            return headers_page(request, "Не удалось обработать файл шапки.", 400, name)
        state.db.add_header(name, pdf_path)
        return RedirectResponse("/headers", status_code=303)

    @app.post("/headers/{header_id}/delete")
    def delete_header(request: Request, header_id: int):
        state = request.app.state
        header = state.db.get_header(header_id)
        if header is None:
            raise HTTPException(404)
        # Мягкое удаление: файл стирает Worker.cleanup, когда задания на него больше не ссылаются.
        state.db.delete_header(header_id)
        return RedirectResponse("/headers", status_code=303)

    return app


app = create_app()
