"""Тестовый «сайт DNS» для сквозной проверки (scripts/e2e.sh).

Отдаёт страницы на основе tests/fixtures/sample_page.html, где все адреса
картинок и документов указывают на этот же сервер, и настоящие JPEG.
Запуск: python e2e_site.py <каталог fixtures> [порт] [базовый адрес]
"""
import io
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw

FIXTURES = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures")
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8080
BASE = sys.argv[3] if len(sys.argv) > 3 else f"http://testsite:{PORT}"
PRODUCT = "/product/abc123/test-pylesos/"


def jpeg(color, size=(800, 800), step=40) -> bytes:
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    inverse = tuple(255 - c for c in color)
    for x in range(0, size[0], step):
        draw.line([(x, 0), (x, size[1])], fill=inverse, width=3)
    draw.ellipse([size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4], fill=inverse)
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def build_routes() -> dict:
    html = (FIXTURES / "sample_page.html").read_text(encoding="utf-8")
    html = html.replace("https://c.dns-shop.ru", BASE).replace("https://drv.dns-shop.ru", BASE)
    chars = "<html><body><h1>Характеристики</h1>" + "".join(
        '<div class="product-characteristics__spec">'
        f'<div class="product-characteristics__spec-title">Параметр {i}</div>'
        f'<div class="product-characteristics__spec-value">Значение {i}</div></div>'
        for i in range(6)) + "</body></html>"
    driver = f'<html><body><a href="{BASE}/files/manual-full.pdf">Полная инструкция</a></body></html>'
    page = "text/html; charset=utf-8"
    jpg = "image/jpeg"
    return {
        "/catalog/i5063510/": (302, page, b"", {"Location": PRODUCT}),
        PRODUCT: (200, page, html.encode(), {}),
        "/product/characteristics/abc123/test-pylesos/": (200, page, chars.encode(), {}),
        "/product/driver/abc123/test-pylesos/": (200, page, driver.encode(), {}),
        "/thumb/st1/fit/0/0/aaa/photo1.jpg": (200, jpg, jpeg((200, 30, 30)), {}),
        "/thumb/st1/fit/200/200/aaa/photo1.jpg": (200, jpg, jpeg((200, 30, 30), (200, 200), 10), {}),
        "/thumb/st1/fit/0/0/bbb/photo2.jpg": (200, jpg, jpeg((30, 160, 30), step=25), {}),
        "/thumb/st1/fit/0/0/ccc/photo3.jpg": (200, jpg, jpeg((30, 30, 200), (900, 600), 60), {}),
    }


ROUTES = build_routes()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status, ctype, body, extra = ROUTES.get(self.path.split("?")[0], (404, "text/plain", b"", {}))
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    print(f"test site on :{PORT}, base {BASE}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
