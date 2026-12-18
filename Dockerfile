# Стадия 1: только источник браузера Chromium нужной для Playwright 1.63 сборки.
FROM mcr.microsoft.com/playwright/python:v1.63.0-noble AS browsers

# Стадия 2: итоговый образ.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PATH=/opt/venv/bin:$PATH \
    DATA_DIR=/data

# Python 3.12, LibreOffice Writer (конвертация шапок), шрифты DejaVu.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        python3.12 python3.12-venv ca-certificates \
        libreoffice-writer-nogui fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

# Зависимости Python (pytest/httpx нужны только для тестов).
# PyMuPDF ставится без зависимостей: его необязательные модули разметки
# (onnxruntime, numpy, networkx и др., ~250 МБ) приложению не нужны.
# Необязательный секрет build_ca — корневой сертификат корпоративного
# HTTPS-прокси только на время сборки (в образ не попадает):
#   docker build --secret id=build_ca,src=/path/ca.crt -t dns-cards:1.0 .
COPY requirements.txt /tmp/requirements.txt
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi \
 && python3.12 -m venv /opt/venv \
 && grep -Ev '^(pytest|httpx|pymupdf)==' /tmp/requirements.txt > /tmp/req-prod.txt \
 && pip install -r /tmp/req-prod.txt \
 && pip install --no-deps "$(grep -E '^pymupdf==' /tmp/requirements.txt)" \
 && rm /tmp/requirements.txt /tmp/req-prod.txt

# Системные библиотеки Chromium (через apt, браузер не скачивается).
RUN apt-get update \
 && python -m playwright install-deps chromium \
 && apt-get install -y --no-install-recommends libnss3-tools \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

# Chromium и headless shell из официального образа Playwright той же версии.
# Номер сборки 1243 соответствует playwright==1.63.0 (requirements.txt): при смене версии обновить оба.
COPY --from=browsers /ms-playwright/chromium-1243 /ms-playwright/chromium-1243
COPY --from=browsers /ms-playwright/chromium_headless_shell-1243 /ms-playwright/chromium_headless_shell-1243

RUN useradd --uid 10001 --user-group --create-home --shell /usr/sbin/nologin app \
 && mkdir -p /data \
 && chown app:app /data

WORKDIR /app
COPY app /app/app
# Сертификат корпоративного прокси (certs/proxy-ca.crt → /certs) добавляется
# в хранилище Chromium при каждом старте контейнера.
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

USER app
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import json,sys,urllib.request; r=json.load(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)); sys.exit(0 if r.get('status')=='ok' and r.get('worker') and r.get('browser') else 1)"]

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["uvicorn", "app.web:app", "--host", "0.0.0.0", "--port", "8000"]
