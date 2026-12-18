#!/bin/sh
# Доверие корневому сертификату корпоративного HTTPS-прокси для Chromium.
# Файл certs/proxy-ca.crt (PEM, можно несколько сертификатов) монтируется в /certs.
set -e
CA=/certs/proxy-ca.crt
if [ -s "$CA" ]; then
    DB="sql:$HOME/.pki/nssdb"
    mkdir -p "$HOME/.pki/nssdb"
    [ -f "$HOME/.pki/nssdb/cert9.db" ] || certutil -N --empty-password -d "$DB"
    TMP=$(mktemp -d)
    awk -v dir="$TMP" '/-----BEGIN CERTIFICATE-----/{n++} n{print > (dir "/ca" n ".pem")}' "$CA"
    COUNT=0
    for f in "$TMP"/ca*.pem; do
        [ -s "$f" ] || continue
        COUNT=$((COUNT + 1))
        certutil -A -n "proxy-ca-$COUNT" -t "C,," -i "$f" -d "$DB"
    done
    rm -rf "$TMP"
    echo "Добавлено сертификатов прокси: $COUNT" >&2
fi
exec "$@"
