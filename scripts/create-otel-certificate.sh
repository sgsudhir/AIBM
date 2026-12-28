#!/bin/sh
set -eu

destination="${1:-secrets/otel}"
parent=$(dirname "$destination")
mkdir -p "$parent"
if ! mkdir -m 700 "$destination"; then
    echo "Certificate directory already exists or cannot be created: $destination" >&2
    exit 1
fi

umask 077
openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 365 \
    -keyout "$destination/server.key" \
    -out "$destination/server.crt" \
    -subj "/CN=localhost" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" \
    -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=critical,digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth"

echo "Created local OTLP certificate in $destination"
