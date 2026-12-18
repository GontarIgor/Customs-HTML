import re

_SKU_RE = re.compile(r"[0-9A-Za-z_-]+")
_HEADER_WORDS = {"sku", "code", "код", "товара"}
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL",
                 *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def build_product_url(code: str, prefix: str) -> str:
    """Формирует короткую ссылку DNS по SKU."""
    code = str(code).strip()
    if not code:
        raise ValueError("Укажите SKU (код товара).")
    if not _SKU_RE.fullmatch(code):
        raise ValueError(f"Некорректный SKU «{code}»: допустимы цифры и латинские буквы.")
    return f"{prefix}{code}/"


def parse_sku_list(text: str) -> tuple[list[str], list[str]]:
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()

    for token in re.split(r"[\s,;]+", text):
        token = token.strip()
        if not token or token.lower() in _HEADER_WORDS:
            continue
        if not _SKU_RE.fullmatch(token):
            if token not in invalid:
                invalid.append(token)
            continue
        if token not in seen:
            seen.add(token)
            valid.append(token)

    return valid, invalid


def safe_filename(code: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]', "_", str(code).strip())
    if name.split(".")[0].upper() in _WIN_RESERVED:
        name = "_" + name
    return name
