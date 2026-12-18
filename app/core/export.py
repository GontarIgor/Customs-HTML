"""Безопасная выгрузка в xlsx."""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

BASE_FIELDS = [
    "code", "url", "name", "brand", "sku",
    "availability", "description", "images", "documents",
]


def _documents_text(documents: list[dict]) -> str:
    lines = []
    for doc in documents or []:
        details = f" ({doc['details']})" if doc.get("details") else ""
        lines.append(f"{doc.get('title', '')}{details}: {doc.get('url', '')}")
    return "\n".join(lines)


def _cell(item: dict, field: str):
    if field == "documents":
        return _documents_text(item.get("documents"))
    if field == "images":
        return "\n".join(item.get("images") or ([item["image"]] if item.get("image") else []))
    return item.get(field, "")


def _safe(value):
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if value.startswith("="):  # формула; «-20 °C» и «+7 …» остаются как есть
            value = "'" + value
    return value


def _to_rows(items: list[dict]) -> tuple[list[str], list[list]]:
    names: list[str] = []
    for item in items:
        for key in (item.get("characteristics") or {}):
            if not str(key).startswith("_") and key not in names:
                names.append(key)
    header = BASE_FIELDS + [f"Хар: {key}" for key in names]
    rows = []
    for item in items:
        chars = item.get("characteristics") or {}
        rows.append([_cell(item, f) for f in BASE_FIELDS] + [chars.get(k, "") for k in names])
    return header, rows


def save_products_xlsx(items: list[dict], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    header, rows = _to_rows(list(items))
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Товары"
    sheet.append([_safe(h) for h in header])
    for row in rows:
        sheet.append([_safe(v) for v in row])
    workbook.save(path)
    return path
