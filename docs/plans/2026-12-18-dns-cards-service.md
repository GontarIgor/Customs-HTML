# Сервис «Карточки товаров DNS» — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Веб-сервис в Docker: список SKU → PDF-карточки товаров DNS, одна общая очередь и один браузер на сервер.

**Architecture:** Один процесс FastAPI (uvicorn) с фоновым потоком-обработчиком. Состояние в SQLite, файлы в `/data`. Ядро (разбор, фото, PDF, шапка) перенесено из `main.py` в пакет `app/core` с исправлениями аудита. Сетевой доступ к сайту только из `app/core/browser.py`.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, Jinja2, python-multipart, Playwright 1.63 (Chromium), BeautifulSoup4, reportlab, Pillow, PyMuPDF, openpyxl, LibreOffice Writer, pytest, httpx.

**Spec:** `docs/2026-12-18-dns-cards-service-design.md`; исходный код — `/home/user/dns_app/main.py`.

## Global Constraints

- Пауза между товарами: случайная, `PAUSE_MIN=3`, `PAUSE_MAX=7` секунд, общая для всего сервера.
- Срок хранения результатов: `RETENTION_DAYS=30`.
- Chromium запускается с `chromium_sandbox` = `CHROMIUM_SANDBOX` (по умолчанию `1`).
- Ссылки на документацию и адреса картинок: только `https`, хост равен `ALLOWED_DOMAIN` (`dns-shop.ru`) или оканчивается на `.` + он.
- Лимит ответа при скачивании: `MAX_DOWNLOAD_MB=20`; картинка больше `MAX_IMAGE_PIXELS=40_000_000` пикселей отклоняется.
- Адрес товара: `CATALOG_PREFIX` + SKU + `/`, по умолчанию `https://www.dns-shop.ru/catalog/i`.
- Данные: `DATA_DIR=/data`. Процесс в контейнере работает от непривилегированного пользователя.
- Без авторизации; IP автора задания пишется в журнал.
- Интерфейс на русском.

## Review Focus

1. Контейнер перезапустился посреди задания → строки «Загрузка…» возвращаются в очередь и обрабатываются после старта (тест в Task 4).
2. Сайт отвечает 403 или капчей → строка получает короткое понятное сообщение без журнала Playwright, задание продолжается (тест в Task 3 и Task 4).
3. Два пользователя одновременно создают задания → обрабатываются по очереди, пауза общая (тест в Task 4).
4. Excel, где SKU записаны числами и заголовок «Код товара» → SKU читаются без `.0` (тест в Task 5).
5. Битый или пустой файл шапки → отклоняется при загрузке понятным сообщением, а не ломает задание потом (тест в Task 5).

---

## File Structure

```
dns-service/
  app/
    __init__.py
    config.py          # Settings из переменных окружения
    core/
      sku.py           # разбор списка SKU, адрес товара, безопасное имя файла
      parse.py         # разбор HTML: товар, характеристики, фото, документы; фильтр ссылок
      images.py        # открытие картинок с лимитами, dhash, отбор и дубли
      pdf.py           # сборка PDF-карточки
      header.py        # шапка: Word→PDF через LibreOffice, обрезка, наложение
      export.py        # безопасная выгрузка в xlsx
      browser.py       # Playwright: запуск браузера, загрузка страниц и фото
      product.py       # get_product_info: три страницы → dict товара
    db.py              # SQLite: задания, строки, шапки, журнал
    worker.py          # поток-обработчик очереди, хранение, отмена
    web.py             # FastAPI: страницы и JSON
    templates/         # base.html, index.html, job.html, headers.html
    static/            # app.js, style.css
  tests/               # pytest; fixtures/sample_page.html, fixtures/header.docx
  Dockerfile
  docker-compose.yml
  requirements.txt
  README.md
```

---

### Task 1: Ядро — SKU и разбор страниц

**Files:**
- Create: `app/__init__.py`, `app/config.py`, `app/core/__init__.py`, `app/core/sku.py`, `app/core/parse.py`, `requirements.txt`
- Test: `tests/test_parse.py`, `tests/fixtures/sample_page.html` (страница из `/home/user/dns_app/test/sample_page.html`)

**Interfaces:**
- Produces:
  - `Settings` (dataclass): `data_dir: Path, catalog_prefix: str, allowed_domain: str, pause_min: float, pause_max: float, retention_days: int, chromium_sandbox: bool, browser_channel: str | None, max_download_mb: int, max_image_pixels: int`; `load_settings() -> Settings` (из окружения, значения по умолчанию из Global Constraints).
  - `parse_sku_list(text: str) -> tuple[list[str], list[str]]`, `build_product_url(code: str, prefix: str) -> str`, `safe_filename(code: str) -> str` (зарезервированные имена Windows получают префикс `_`).
  - `is_allowed_url(url: str, domain: str) -> bool`.
  - `parse_product_page(html: str, url: str, domain: str) -> dict` (ключи как в `main.py`), `parse_characteristics(html: str) -> dict[str, str]`, `parse_images(soup, base_url, domain, extra=None) -> list[str]`, `parse_documents(html, base_url, domain, all_links=False) -> list[dict]`, `characteristics_url(url) -> str`, `driver_url(url) -> str`.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_sample_page(sample_html):
    info = parse_product_page(sample_html, URL, "dns-shop.ru")
    assert info["name"] == "Пылесос Тест VC-100 (образец)"
    assert info["brand"] == "Тест" and info["availability"] == "InStock"
    assert len(info["images"]) == 3
    assert info["characteristics"]["Мощность"] == "2000 Вт"

def test_documents_only_https_allowed_domain(sample_html):
    urls = [d["url"] for d in parse_documents(sample_html, URL, "dns-shop.ru", all_links=True)]
    assert urls == ["https://drv.dns-shop.ru/manual.pdf"]   # file:, \\host, JAVASCRIPT: отброшены

def test_is_allowed_url():
    assert is_allowed_url("https://c.dns-shop.ru/a.jpg", "dns-shop.ru")
    assert not is_allowed_url("http://c.dns-shop.ru/a.jpg", "dns-shop.ru")
    assert not is_allowed_url("https://evil-dns-shop.ru/a.jpg", "dns-shop.ru")
    assert not is_allowed_url("https://169.254.169.254/x.jpg", "dns-shop.ru")

def test_sku_list_and_filename():
    assert parse_sku_list("Код товара\n5063510\n5063510;12,bad.sku") == (["5063510", "12"], ["bad.sku"])
    assert safe_filename("CON") == "_CON" and safe_filename("123") == "123"
```

- [ ] **Step 2: Run tests, expect FAIL (модули не существуют)** — `pytest tests/test_parse.py -v`
- [ ] **Step 3: Перенести функции из `main.py` в `sku.py`/`parse.py`, добавив параметр `domain` и фильтр `is_allowed_url` во все места, где отбираются адреса картинок и ссылки.**
- [ ] **Step 4: Run tests, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "core: sku parsing and page parsing with safe links"`

### Task 2: Ядро — картинки, PDF, шапка, Excel

**Files:**
- Create: `app/core/images.py`, `app/core/pdf.py`, `app/core/header.py`, `app/core/export.py`
- Test: `tests/test_documents.py`, `tests/fixtures/header.docx` (из `/home/user/dns_app/test/header.docx`)

**Interfaces:**
- Consumes: `Settings` (Task 1).
- Produces:
  - `open_image(raw: bytes, max_pixels: int) -> PIL.Image.Image` — только JPEG/PNG/WEBP/GIF, иначе `ValueError`; `LOAD_TRUNCATED_IMAGES` не включается.
  - `prepare_pictures(raw_by_url: dict[str, bytes | str], urls: list[str], max_pixels: int) -> tuple[list[Image], list[dict], int]`. Повтор — расстояние dhash ≤ 4 **и** близкий средний цвет (разница каналов ≤ 24); сетевых запросов нет.
  - `save_product_pdf(info: dict, path: Path, pictures: list[Image], header_pdf: Path | None) -> Path` — длинное значение характеристики режется на части ≤ 1500 символов, ключ продолжения — «… (продолжение)».
  - `HeaderError`, `prepare_header(src: Path, work_dir: Path) -> Path` (PDF как есть, .docx/.doc/.odt/.rtf через `soffice --headless --convert-to pdf`, таймаут 120 с; пустая шапка → `HeaderError`), `stamp_header(...)`.
  - `save_products_xlsx(items: list[dict], path: Path) -> Path` — строки на `= + - @` получают префикс `'`, недопустимые для Excel управляющие символы удаляются.

- [ ] **Step 1: Write the failing tests**

```python
def test_bomb_rejected():          # 12000×12000 PNG
    with pytest.raises(ValueError): open_image(big_png, 40_000_000)

def test_tiff_rejected():
    with pytest.raises(ValueError): open_image(tiff_bytes, 40_000_000)

def test_same_layout_different_color_not_duplicate():
    pics, errors, dups = prepare_pictures({"a": green_rect, "b": blue_rect}, ["a", "b"], 40_000_000)
    assert len(pics) == 2 and dups == 0

def test_resized_copy_is_duplicate():
    pics, _, dups = prepare_pictures({"a": big, "b": small_copy}, ["a", "b"], 40_000_000)
    assert len(pics) == 1 and dups == 1

def test_long_characteristic_builds(tmp_path):
    info = {"name": "x", "characteristics": {"Совместимость": "модель X; " * 1500}}
    assert save_product_pdf(info, tmp_path / "a.pdf", [], None).exists()

def test_pdf_with_word_header(tmp_path):
    hdr = prepare_header(FIXTURES / "header.docx", tmp_path)
    out = save_product_pdf({"name": "Тест"}, tmp_path / "b.pdf", [], hdr)
    assert "ООО «Пример»" in pymupdf.open(out)[0].get_text()

def test_empty_header_rejected(tmp_path):
    with pytest.raises(HeaderError): prepare_header(blank_pdf, tmp_path)

def test_xlsx_safe(tmp_path):
    p = save_products_xlsx([{"code": "1", "name": "A\x0bB", "characteristics": {"F": "=HYPERLINK(1)"}}], tmp_path / "t.xlsx")
    row = [c.value for c in openpyxl.load_workbook(p).active[2]]
    assert "AB" in row and "'=HYPERLINK(1)" in row
```

- [ ] **Step 2: Run, expect FAIL** — `pytest tests/test_documents.py -v`
- [ ] **Step 3: Перенести код из `main.py` (`_open_image`, `_dhash`, `_prepare_pictures`, `save_product_pdf`, шапка, `save_product_info` для xlsx) с изменениями из Interfaces.** Шрифт: DejaVu Sans (`/usr/share/fonts/truetype/dejavu/`), путь настраивается `FONT_PATH`/`FONT_BOLD_PATH`.
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "core: images, pdf, header, xlsx with audit fixes"`

### Task 3: Ядро — браузер и сбор товара

**Files:**
- Create: `app/core/browser.py`, `app/core/product.py`
- Test: `tests/test_browser.py` (локальный HTTP-сервер на `127.0.0.1` отдаёт `sample_page.html` и картинки; `allowed_domain="127.0.0.1"`, https-проверка ослаблена флагом `allow_http_for_tests=True` только в тестах)

**Interfaces:**
- Consumes: Task 1, Task 2.
- Produces:
  - `launch_browser(playwright, s: Settings)` → `chromium.launch(headless=True, chromium_sandbox=s.chromium_sandbox, channel=s.browser_channel)`.
  - `class ProductFetcher: __init__(self, s: Settings); start(); close(); fetch(code: str) -> dict` — dict товара + `_image_bytes`; ошибки поднимает как `FetchError(short_message: str)` с первой строкой сообщения, не длиннее 200 символов.
  - Скачивание картинок через браузер с проверкой `Content-Length`/длины тела ≤ `max_download_mb`; запасной `urllib` не используется.
  - Ответ 401/403/429 или страница без названия → `FetchError("Сайт отклонил запрос (HTTP 403)")` / `FetchError("Страница не вернула название товара (капча, товар снят или изменилась разметка)")`.

- [ ] **Step 1: Write the failing tests**

```python
def test_fetch_from_local_site(local_site, settings):
    f = ProductFetcher(settings); f.start()
    try: info = f.fetch("5063510")
    finally: f.close()
    assert info["name"].startswith("Пылесос Тест")
    assert any(isinstance(v, bytes) for v in info["_image_bytes"].values())

def test_forbidden_gives_short_error(local_site_403, settings):
    f = ProductFetcher(settings); f.start()
    with pytest.raises(FetchError, match="HTTP 403"): f.fetch("1")
    f.close()
```

- [ ] **Step 2: Run, expect FAIL** — `pytest tests/test_browser.py -v`
- [ ] **Step 3: Перенести `fetch_html`, `_browse_viewer`, `_browse_gallery`, `_browser_download`, заглушку, `get_product_info` из `main.py`; браузер запускается один раз в `start()`, контекст — на каждую страницу; `debug_*.html` не пишутся.** Исправить сравнение в `_browse_viewer`: проверка повтора по абсолютному адресу.
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "core: playwright fetcher with sandbox and limits"`

### Task 4: Очередь, хранение, обработчик

**Files:**
- Create: `app/db.py`, `app/worker.py`
- Test: `tests/test_worker.py` (подменный fetcher без сети, паузы 0)

**Interfaces:**
- Consumes: `ProductFetcher` (интерфейс `start/close/fetch`), `save_product_pdf`, `prepare_pictures`, `save_products_xlsx`.
- Produces:
  - Таблицы: `jobs(id TEXT PK, created_at, client_ip, header_id, status)`, `items(job_id, pos, sku, status, message, name, photos_found, photos_loaded, docs_json)`, `headers(id, name, pdf_path, created_at)`. Статусы строк: `wait`, `run`, `ok`, `err`, `stopped`.
  - `Db(path)`: `create_job(skus, client_ip, header_id) -> str`, `job(job_id) -> dict | None`, `items(job_id) -> list[dict]`, `next_item() -> dict | None` (старейшее `wait` по `created_at`, `pos`), `set_item(...)`, `stop_job(job_id)`, `retry_failed(job_id) -> int`, `reset_running()`, `delete_jobs_older(days) -> list[str]`, `add_header/list_headers/get_header/delete_header`.
  - `Worker(db, s, fetcher_factory, sleep=time.sleep)`: `start()`, `stop()`. Цикл: взять строку → `run` → fetch → PDF в `/data/jobs/<id>/pdf/<safe_filename>.pdf` → `ok` (или `err` с сообщением); `ok` ставится только после успешного PDF. Между товарами — пауза `uniform(pause_min, pause_max)` (общая). При старте `reset_running()` и удаление старых заданий раз в час. Отчёты `images_report.txt` и `errors.txt` — в папке задания, перезаписываются по текущему состоянию.

- [ ] **Step 1: Write the failing tests**

```python
def test_two_jobs_processed_in_order_with_global_pause(db, worker_factory):
    j1 = db.create_job(["1", "2"], "10.0.0.1", None); j2 = db.create_job(["3"], "10.0.0.2", None)
    sleeps = []; w = worker_factory(sleep=sleeps.append); run_until_idle(w)
    assert [i["status"] for i in db.items(j1) + db.items(j2)] == ["ok"] * 3
    assert len(sleeps) == 2

def test_pdf_failure_is_error_not_success(db, worker_factory, monkeypatch):
    monkeypatch.setattr(worker_mod, "save_product_pdf", boom)
    j = db.create_job(["1"], "ip", None); run_until_idle(worker_factory())
    assert db.items(j)[0]["status"] == "err"

def test_fetch_error_message_kept_short(db, worker_factory):   # fetcher кидает FetchError("Сайт отклонил запрос (HTTP 403)")
    ...; assert db.items(j)[0]["message"] == "Сайт отклонил запрос (HTTP 403)"

def test_running_items_resumed_after_restart(db):
    j = db.create_job(["1"], "ip", None); db.set_item(j, 0, status="run"); db.reset_running()
    assert db.items(j)[0]["status"] == "wait"

def test_stop_and_retry(db):
    j = db.create_job(["1", "2"], "ip", None); db.stop_job(j)
    assert {i["status"] for i in db.items(j)} == {"stopped"}
    assert db.retry_failed(j) == 2

def test_retention_removes_files(db, tmp_path): ...  # задание старше 30 дней удаляется вместе с папкой
```

- [ ] **Step 2: Run, expect FAIL** — `pytest tests/test_worker.py -v`
- [ ] **Step 3: Implement `db.py` (sqlite3, `check_same_thread=False`, блокировка `threading.Lock`) и `worker.py`.**
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "queue, storage and background worker"`

### Task 5: Веб-интерфейс

**Files:**
- Create: `app/web.py`, `app/templates/base.html`, `index.html`, `job.html`, `headers.html`, `app/static/app.js`, `app/static/style.css`
- Test: `tests/test_web.py` (FastAPI `TestClient`, обработчик не запускается)

**Interfaces:**
- Consumes: `Db`, `Worker`, `prepare_header`, `parse_sku_list`, `save_products_xlsx`, `load_settings`.
- Produces маршруты:
  - `GET /` — форма: поле SKU, загрузка .xlsx, выбор шапки, список последних 50 заданий.
  - `POST /jobs` (form: `skus`, `file`, `header_id`) → 303 на `/jobs/{id}`; без SKU — 400 с текстом «Не найдено ни одного SKU».
  - `GET /jobs/{id}` — страница; `GET /api/jobs/{id}` — JSON `{job, items, counts}`.
  - `POST /jobs/{id}/stop`, `POST /jobs/{id}/retry`.
  - `GET /jobs/{id}/pdf/{sku}`, `GET /jobs/{id}/zip`, `GET /jobs/{id}/xlsx`.
  - `GET /headers`, `POST /headers` (загрузка; `HeaderError` → 400 с текстом ошибки), `POST /headers/{id}/delete`.
  - `GET /health` → `{"status": "ok", "worker": bool}`.
  - Чтение Excel: столбец `sku`, `code`, `код` или `код товара`; числа без `.0`; лимит файла 5 МБ, строк 5000.

- [ ] **Step 1: Write the failing tests**

```python
def test_create_job_from_text(client):
    r = client.post("/jobs", data={"skus": "5063510\n123"}, follow_redirects=False)
    assert r.status_code == 303
    assert [i["sku"] for i in client.get("/api" + r.headers["location"]).json()["items"]] == ["5063510", "123"]

def test_create_job_from_xlsx_numbers(client):   # заголовок «Код товара», значения 5063510 и 123.0
    ...; assert skus == ["5063510", "123"]

def test_empty_input_400(client):
    assert client.post("/jobs", data={"skus": "  "}).status_code == 400

def test_bad_header_rejected(client):
    r = client.post("/headers", files={"file": ("h.pdf", b"not a pdf", "application/pdf")}, data={"name": "x"})
    assert r.status_code == 400

def test_zip_contains_pdfs(client, finished_job): ...
def test_pdf_path_traversal_404(client, finished_job):
    assert client.get(f"/jobs/{finished_job}/pdf/..%2F..%2Fapp.db").status_code == 404
```

- [ ] **Step 2: Run, expect FAIL** — `pytest tests/test_web.py -v`
- [ ] **Step 3: Implement routes and templates.** Страница задания опрашивает `/api/jobs/{id}` раз в 2 с; таблица: SKU, статус, название/сообщение, фото, документация (раскрывающийся список ссылок с `rel="noopener noreferrer"`), PDF. Все значения вставляются через `textContent`.
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "web ui and api"`

### Task 6: Docker-образ и документация

**Files:**
- Create: `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `README.md`
- Test: сборка и запуск образа; сквозная проверка против локального тестового сайта в контейнере

**Interfaces:**
- Consumes: всё приложение; `uvicorn app.web:app --host 0.0.0.0 --port 8000`.
- Produces: образ `dns-cards:1.0`; том `/data`; порт `8000`; healthcheck на `/health`.

- [ ] **Step 1: Dockerfile.** Стадия 1: `mcr.microsoft.com/playwright/python:v1.63.0-noble` как источник `/ms-playwright/chromium*`. Стадия 2: `ubuntu:24.04`, `python3.12` + venv, `python -m playwright install-deps chromium`, `libreoffice-writer-nogui`, `fonts-dejavu-core`, копия Chromium, пользователь `app` (uid 10001), `PLAYWRIGHT_BROWSERS_PATH=/ms-playwright`.
- [ ] **Step 2: Build** — `docker build -t dns-cards:1.0 .` → успешно.
- [ ] **Step 3: Run and check health** — `docker compose up -d` → `curl -s localhost:8000/health` → `{"status":"ok","worker":true}`.
- [ ] **Step 4: Песочница в контейнере** — запустить задание против тестового сайта (`CATALOG_PREFIX`/`ALLOWED_DOMAIN` на тестовый сервер, `ALLOW_HTTP_FOR_TESTS=1`); ожидается статус `ok` и PDF. Если песочница не стартует — добавить в compose seccomp-профиль Chromium и описать в README; `CHROMIUM_SANDBOX=0` только как документированный крайний случай.
- [ ] **Step 5: README** — установка, переменные окружения, обновление, резервное копирование `/data`, ограничения (нет авторизации — только внутренняя сеть), что открыть в прокси/межсетевом экране.
- [ ] **Step 6: Commit** — `git commit -m "docker image, compose and docs"`
