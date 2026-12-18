"""Шапка: Word -> PDF через LibreOffice, обрезка, наложение."""
import logging
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

import pymupdf as fitz

log = logging.getLogger(__name__)

CONVERT_TIMEOUT = 120
WORD_EXTENSIONS = (".docx", ".doc", ".dotx", ".rtf", ".odt")
EMPTY_MSG = "Шапка пустая: на первой странице документа нет содержимого."


class HeaderError(Exception):
    """Не удалось подготовить шапку документа."""


def _find_soffice() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def _docx_to_pdf(src: Path, work_dir: Path) -> Path:
    work_dir.mkdir(parents=True, exist_ok=True)
    target = work_dir / (src.stem + ".pdf")
    target.unlink(missing_ok=True)
    soffice = _find_soffice()
    if not soffice:
        raise HeaderError("Не удалось преобразовать шапку: LibreOffice не найден.")
    with tempfile.TemporaryDirectory(prefix="lo-profile-") as profile:
        try:
            # Своя группа процессов: при зависании убиваем soffice вместе с дочерними.
            proc = subprocess.Popen(
                [soffice, f"-env:UserInstallation=file://{Path(profile).resolve()}",
                 "--headless", "--convert-to", "pdf",
                 "--outdir", str(work_dir.resolve()), str(src.resolve())],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except Exception as error:
            raise HeaderError(f"Не удалось преобразовать шапку в PDF: {error.__class__.__name__}")
        try:
            _out, err = proc.communicate(timeout=CONVERT_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            log.warning("LibreOffice: превышено время ожидания (%s с), процесс остановлен", CONVERT_TIMEOUT)
            raise HeaderError("Не удалось преобразовать шапку в PDF: превышено время ожидания.")
        if proc.returncode != 0:
            log.warning("LibreOffice завершился с кодом %s: %s", proc.returncode,
                        err.decode("utf-8", "replace").strip()[:2000])
            raise HeaderError("Не удалось преобразовать шапку в PDF: ошибка LibreOffice.")
    if not target.exists():
        raise HeaderError("Не удалось преобразовать шапку в PDF: файл повреждён или не поддерживается.")
    return target


def header_clip(header_pdf: str | Path):
    try:
        with fitz.open(str(header_pdf)) as doc:
            if doc.page_count < 1 or not doc.is_pdf:
                raise HeaderError(EMPTY_MSG)
            page = doc[0]
            rects = [fitz.Rect(block[:4]) for block in page.get_text("blocks")]
            rects += [fitz.Rect(item["rect"]) for item in page.get_drawings()]
            rects += [fitz.Rect(item["bbox"]) for item in page.get_image_info()]
            rects = [r for r in rects if r.is_valid and not r.is_infinite]
            if not rects:
                raise HeaderError(EMPTY_MSG)
            clip = fitz.Rect(rects[0])
            for rect in rects[1:]:
                clip |= rect
            clip = fitz.Rect(clip.x0 - 2, clip.y0 - 2, clip.x1 + 2, clip.y1 + 2) & page.rect
            if clip.width < 1 or clip.height < 1:
                raise HeaderError(EMPTY_MSG)
            return clip
    except HeaderError:
        raise
    except Exception:
        raise HeaderError("Не удалось прочитать файл шапки: он повреждён или не является PDF.")


def prepare_header(src: Path, work_dir: Path) -> Path:
    src = Path(src)
    if not src.exists():
        raise HeaderError(f"Файл шапки не найден: {src.name}")
    ext = src.suffix.lower()
    if ext == ".pdf":
        header_pdf = src
    elif ext in WORD_EXTENSIONS:
        header_pdf = _docx_to_pdf(src, Path(work_dir))
    else:
        raise HeaderError("Шапка: поддерживаются файлы Word (.docx, .doc) и .pdf")
    header_clip(header_pdf)
    return header_pdf


def header_size(header_pdf, max_width: float, max_height: float) -> tuple[float, float]:
    clip = header_clip(header_pdf)
    scale = min(1.0, max_width / clip.width, max_height / clip.height)
    return clip.width * scale, clip.height * scale


def stamp_header(pdf_file: Path, header_pdf, left: float, top: float,
                 width: float, height: float) -> None:
    clip = header_clip(header_pdf)
    temp = pdf_file.with_suffix(".tmp.pdf")
    with fitz.open(str(header_pdf)) as header, fitz.open(str(pdf_file)) as document:
        page = document[0]
        page.show_pdf_page(fitz.Rect(left, top, left + width, top + height),
                           header, 0, clip=clip)
        document.save(str(temp), garbage=3, deflate=True)
    os.replace(temp, pdf_file)
