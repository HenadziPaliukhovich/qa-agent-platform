#!/usr/bin/env bash
set -e

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR"

echo "=== Docker compose ==="
docker compose ps || true

echo ""
echo "=== Health checks ==="

for item in \
  "qa-task-api http://127.0.0.1:${CONSOLE_PORT:-8001}/health" \
  "qa-orchestrator http://127.0.0.1:${ORCHESTRATOR_PORT:-8002}/health" \
  "qa-llm-gateway http://127.0.0.1:${LLM_GATEWAY_PORT:-8003}/health" \
  "qa-result-service http://127.0.0.1:${RESULT_SERVICE_PORT:-8004}/health" \
  "qa-rag-service http://127.0.0.1:${RAG_SERVICE_PORT:-8005}/health"
do
  name=${item%% http*}
  url=${item#* }
  printf "%s -> " "$name"
  curl -fsS "$url" || echo "not reachable"
done
