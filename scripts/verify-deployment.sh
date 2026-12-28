#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

echo "Validating Compose configuration..."
docker compose config --quiet

echo "Building AIBM image..."
docker compose build aibm

echo "Applying migrations explicitly..."
docker compose run --rm --no-deps aibm alembic upgrade head

echo "Starting application and collector..."
docker compose up -d

echo "Waiting for /ready..."
host_port="${AIBM_HOST_PORT:-8080}"
for _ in $(seq 1 30); do
  if curl --fail --silent --show-error "http://127.0.0.1:${host_port}/ready" >/dev/null; then
    echo "AIBM is ready."
    echo "Verify loopback ports:"
    docker compose ps
    exit 0
  fi
  sleep 1
done

echo "AIBM did not become ready within 30 seconds." >&2
docker compose logs --tail=100 aibm otel-collector >&2
exit 1
