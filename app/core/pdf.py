"""Сборка PDF-карточки товара."""
import io
import os
import re
import threading
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.header import header_size, stamp_header

PDF_MAX_EXTRA = 11
TARGET_IMAGE_PX = 1000
CHUNK = 1500
DEFAULT_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
DEFAULT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

_font_lock = threading.Lock()
_fonts: tuple[str, str] | None = None


def register_fonts() -> tuple[str, str]:
    """Регистрирует шрифты один раз на процесс (FONT_PATH / FONT_BOLD_PATH)."""
    global _fonts
    with _font_lock:
        if _fonts is None:
            regular = os.environ.get("FONT_PATH") or DEFAULT_FONT
            bold = os.environ.get("FONT_BOLD_PATH") or (
                DEFAULT_BOLD if not os.environ.get("FONT_PATH") else regular)
            for p in (regular, bold):
                if not Path(p).exists():
                    raise RuntimeError(f"Не найден шрифт с кириллицей: {p}")
            pdfmetrics.registerFont(TTFont("CardFont", regular))
            pdfmetrics.registerFont(TTFont("CardFont-Bold", bold))
            _fonts = ("CardFont", "CardFont-Bold")
        return _fonts


def split_text(text: str, limit: int = CHUNK) -> list[str]:
    """Режет текст на части <= limit, по возможности по пробелам."""
    parts: list[str] = []
    text = str(text)
    while len(text) > limit:
        cut = max(text.rfind(" ", 0, limit + 1), text.rfind("\n", 0, limit + 1))
        if cut <= 0:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    parts.append(text)
    return parts


def _picture_flowable(image: PILImage.Image, max_width: float, max_height: float):
    if image.width < TARGET_IMAGE_PX:
        scale = TARGET_IMAGE_PX / image.width
        image = image.resize((TARGET_IMAGE_PX, max(1, round(image.height * scale))), PILImage.LANCZOS)
    else:
        image = image.copy()
        image.thumbnail((1600, 1600))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    buffer.seek(0)
    width = max_width
    height = width * image.height / image.width
    if height > max_height:
        height = max_height
        width = height * image.width / image.height
    picture = Image(buffer, width=width, height=height)
    picture.hAlign = "CENTER"
    return picture


def save_product_pdf(info: dict, path: Path, pictures: list[PILImage.Image],
                     header_pdf: Path | None, image_scale: float = 0.6) -> Path:
    regular, bold = register_fonts()
    title_style = ParagraphStyle("CardTitle", fontName=bold, fontSize=16, leading=20, alignment=TA_CENTER)
    heading_style = ParagraphStyle("CardHeading", fontName=bold, fontSize=13, leading=16,
                                   spaceBefore=12, spaceAfter=6)
    text_style = ParagraphStyle("CardText", fontName=regular, fontSize=10, leading=14)
    cell_style = ParagraphStyle("CardCell", fontName=regular, fontSize=9.5, leading=12)
    cell_bold = ParagraphStyle("CardCellBold", parent=cell_style, fontName=bold)

    margin = 1.5 * cm
    page_width, page_height = A4
    content_width = page_width - 2 * margin
    max_image_height = page_height - 2 * margin - 4 * cm

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    document = SimpleDocTemplate(
        str(target), pagesize=A4, leftMargin=margin, rightMargin=margin,
        topMargin=margin, bottomMargin=margin,
        title=str(info.get("name") or "Карточка товара"),
    )

    def paragraph(value, style):
        return Paragraph(escape(str(value or "")).replace("\n", "<br/>"), style)

    frame_pad = 6
    header_box = None
    story = []
    if header_pdf:
        header_w, header_h = header_size(header_pdf, content_width - 2 * frame_pad, max_image_height * 0.5)
        header_box = ((page_width - header_w) / 2, margin + frame_pad, header_w, header_h)
        story.append(Spacer(1, header_h + 0.4 * cm))

    story.extend([paragraph(info.get("name", ""), title_style), Spacer(1, 0.4 * cm)])

    photo_width = content_width * image_scale
    photos = [_picture_flowable(pic, photo_width, max_image_height) for pic in pictures]
    if photos:
        story.extend([photos[0], Spacer(1, 0.2 * cm)])

    if info.get("description"):
        story.extend([paragraph("Описание:", heading_style), paragraph(info["description"], text_style)])

    characteristics = info.get("characteristics") or {}
    if characteristics:
        story.append(paragraph("Характеристики", heading_style))
        rows = []
        for key, value in characteristics.items():
            for index, chunk in enumerate(split_text(value)):
                label = key if index == 0 else f"{key} (продолжение)"
                rows.append([paragraph(label, cell_bold), paragraph(chunk, cell_style)])
        table = Table(rows, colWidths=[content_width * 0.4, content_width * 0.6], repeatRows=0)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#B0B0B0")),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F2F2F2")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(table)

    for photo in photos[1:1 + PDF_MAX_EXTRA]:
        story.extend([Spacer(1, 0.3 * cm), photo])

    document.build(story)
    if header_box:
        stamp_header(target, header_pdf, *header_box)
    return target
