#!/bin/zsh
set -e

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR"

open -a Docker || true

echo "Waiting for Docker to start..."
until docker info >/dev/null 2>&1; do
  sleep 2
done

echo "Starting infrastructure and backend services..."
docker compose up -d --build

echo "Done."
echo "Health check: curl http://127.0.0.1:8001/health"
echo "Logs: docker compose logs -f"
