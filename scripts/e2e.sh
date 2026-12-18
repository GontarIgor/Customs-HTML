#!/usr/bin/env bash
# Сквозная проверка образа dns-cards:1.0 против локального тестового сайта.
#
#   scripts/e2e.sh
#
# Переменные: E2E_PORT (порт на хосте, по умолчанию 18000), E2E_TIMEOUT
# (секунд на задание, 240), BUILD_CA (путь к корневому сертификату
# HTTPS-прокси, если образ нужно собрать за таким прокси), E2E_REBUILD=1
# (пересобрать образ, даже если он уже есть).
# Код выхода 0 — всё прошло, иначе — ошибка. Окружение удаляется в конце.
set -euo pipefail

cd "$(dirname "$0")/.."
export E2E_PORT="${E2E_PORT:-18000}"
TIMEOUT="${E2E_TIMEOUT:-240}"
BASE="http://127.0.0.1:${E2E_PORT}"
SKU="5063510"
PROJECT="dnscards-e2e"
DC=(docker compose -p "$PROJECT" -f docker-compose.yml -f docker-compose.e2e.yml)
TMP="$(mktemp -d)"

fail() { echo "E2E FAIL: $*" >&2; exit 1; }

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        echo "--- журнал dns-cards ---" >&2
        "${DC[@]}" logs --no-color --tail 80 dns-cards >&2 || true
    fi
    "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$TMP"
    exit "$status"
}
trap cleanup EXIT

if [ "${E2E_REBUILD:-0}" = "1" ] || ! docker image inspect dns-cards:1.0 >/dev/null 2>&1; then
    echo "== сборка образа"
    build_args=()
    if [ -n "${BUILD_CA:-}" ]; then build_args+=(--secret "id=build_ca,src=${BUILD_CA}"); fi
    docker build "${build_args[@]}" -t dns-cards:1.0 .
fi

echo "== запуск (тестовый сайт + dns-cards)"
"${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
"${DC[@]}" up -d --wait --wait-timeout 120

health="$(curl -fsS "$BASE/health")"
echo "health: $health"
[ "$health" = '{"status":"ok","worker":true,"browser":true}' ] || fail "неожиданный ответ /health"

echo "== загрузка шапки"
code="$(curl -sS -o /dev/null -w '%{http_code}' -F 'name=Тест' \
    -F "file=@tests/fixtures/header.docx" "$BASE/headers")"
[ "$code" = "303" ] || fail "POST /headers вернул $code"
header_id="$(curl -fsS "$BASE/" | python3 -c '
import re, sys
m = re.search(r"<option value=\"(\d+)\">Тест</option>", sys.stdin.read())
print(m.group(1) if m else "")')"
[ -n "$header_id" ] || fail "шапка «Тест» не найдена на главной"
echo "header_id=$header_id"

echo "== создание задания"
location="$(curl -sS -o /dev/null -w '%{redirect_url}' \
    --data-urlencode "skus=$SKU" --data-urlencode "header_id=$header_id" "$BASE/jobs")"
job_id="${location##*/jobs/}"
job_id="${job_id%%\?*}"
[ -n "$job_id" ] && [ "$job_id" != "$location" ] || fail "POST /jobs не вернул адрес задания ($location)"
echo "job_id=$job_id"

echo "== ожидание завершения (до ${TIMEOUT} с)"
deadline=$(( $(date +%s) + TIMEOUT ))
while :; do
    curl -fsS "$BASE/api/jobs/$job_id" > "$TMP/job.json"
    state="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["job"]["state"])' "$TMP/job.json")"
    if [ "$state" = "done" ] || [ "$state" = "stopped" ]; then break; fi
    [ "$(date +%s)" -lt "$deadline" ] || fail "задание не завершилось, состояние: $state"
    sleep 2
done
python3 - "$TMP/job.json" "$SKU" <<'EOF' || fail "строка задания не в статусе ok"
import json, sys
data = json.load(open(sys.argv[1]))
item = next(i for i in data["items"] if i["sku"] == sys.argv[2])
print(f"state={data['job']['state']} status={item['status']} name={item['name']!r} "
      f"photos={item['photos_loaded']}/{item['photos_found']} docs={len(item['docs'])} "
      f"message={item['message']!r}")
sys.exit(0 if data["job"]["state"] == "done" and item["status"] == "ok" else 1)
EOF

echo "== скачивание PDF и ZIP"
curl -fsS -o "$TMP/card.pdf" "$BASE/jobs/$job_id/pdf/$SKU" || fail "PDF не скачивается"
curl -fsS -o "$TMP/cards.zip" "$BASE/jobs/$job_id/zip" || fail "ZIP не скачивается"
python3 - "$TMP/cards.zip" "$SKU" <<'EOF' || fail "в ZIP нет PDF товара"
import sys, zipfile
names = zipfile.ZipFile(sys.argv[1]).namelist()
print("zip:", names)
sys.exit(0 if f"pdf/{sys.argv[2]}.pdf" in names else 1)
EOF

echo "== проверка текста PDF (PyMuPDF в контейнере)"
"${DC[@]}" exec -T dns-cards python -c '
import sys, pymupdf
doc = pymupdf.open(stream=sys.stdin.buffer.read(), filetype="pdf")
text = " ".join(page.get_text() for page in doc).replace("\n", " ")
print(f"pages={doc.page_count} images={sum(len(p.get_images()) for p in doc)}")
missing = [s for s in ("ООО «Пример»", "Пылесос Тест VC-100") if s not in text]
print("missing:", missing or "-")
sys.exit(1 if missing else 0)
' < "$TMP/card.pdf" || fail "в PDF нет шапки или названия товара"

echo "E2E OK"
