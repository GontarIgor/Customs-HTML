"""Открытие картинок с лимитами, dhash, отбор и дубли. Без сети."""
import io
import warnings

from PIL import Image as PILImage

ALLOWED_FORMATS = ["JPEG", "PNG", "WEBP", "GIF"]
DUP_DISTANCE = 4
DUP_COLOR_DIFF = 24


def open_image(raw: bytes, max_pixels: int) -> PILImage.Image:
    """Открывает JPEG/PNG/WEBP/GIF и возвращает RGB; иначе ValueError."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", PILImage.DecompressionBombWarning)
            image = PILImage.open(io.BytesIO(raw), formats=ALLOWED_FORMATS)
            width, height = image.size
            if width * height > max_pixels:
                raise ValueError(
                    f"изображение слишком большое: {width}×{height} пикселей")
            image.load()
            if image.mode in ("RGBA", "LA", "P"):
                image = image.convert("RGBA")
                background = PILImage.new("RGB", image.size, "white")
                background.paste(image, mask=image.getchannel("A"))
                return background
            return image.convert("RGB")
    except ValueError:
        raise
    except PILImage.UnidentifiedImageError:
        if raw[:1] == b"<":
            raise ValueError(
                "вместо изображения получена HTML-страница (вероятно, блокировка)")
        raise ValueError("формат изображения не поддерживается")
    except (PILImage.DecompressionBombWarning, PILImage.DecompressionBombError):
        raise ValueError("изображение слишком большое")
    except Exception as error:
        raise ValueError(f"не удалось открыть изображение: {error.__class__.__name__}: {error}")


def dhash(image: PILImage.Image) -> int:
    small = image.convert("L").resize((9, 8), PILImage.LANCZOS).tobytes()
    value = 0
    for row in range(8):
        for col in range(8):
            value = (value << 1) | (small[row * 9 + col] > small[row * 9 + col + 1])
    return value


def mean_color(image: PILImage.Image) -> tuple[float, float, float]:
    r, g, b = image.convert("RGB").resize((1, 1), PILImage.BOX).getpixel((0, 0))
    return float(r), float(g), float(b)


def _is_duplicate(a: tuple[int, tuple], b: tuple[int, tuple]) -> bool:
    if bin(a[0] ^ b[0]).count("1") > DUP_DISTANCE:
        return False
    return all(abs(x - y) <= DUP_COLOR_DIFF for x, y in zip(a[1], b[1]))


def prepare_pictures(
    raw_by_url: dict[str, "bytes | str"],
    urls: list[str],
    max_pixels: int,
) -> tuple[list[PILImage.Image], list[dict], int]:
    """Возвращает (картинки в порядке urls, ошибки, число дублей)."""
    kept: list[tuple[tuple[int, tuple], PILImage.Image]] = []
    errors: list[dict] = []
    duplicates = 0
    for url in urls:
        raw = raw_by_url.get(url)
        if raw is None:
            errors.append({"url": url, "error": "не скачано"})
            continue
        if isinstance(raw, str):
            errors.append({"url": url, "error": raw})
            continue
        try:
            image = open_image(raw, max_pixels)
        except ValueError as error:
            errors.append({"url": url, "error": str(error)})
            continue
        sig = (dhash(image), mean_color(image))
        for index, (kept_sig, kept_image) in enumerate(kept):
            if _is_duplicate(sig, kept_sig):
                duplicates += 1
                if image.width * image.height > kept_image.width * kept_image.height:
                    kept[index] = (sig, image)
                break
        else:
            kept.append((sig, image))
    return [image for _, image in kept], errors, duplicates
