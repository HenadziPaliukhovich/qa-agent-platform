#!/usr/bin/env bash
# Starts the whole stack. Uses the Ollama application on a Mac when it runs, because a container
# there has no GPU. In all other cases Ollama runs in a container and downloads the model.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if ! docker info >/dev/null 2>&1; then
  if [ "$(uname)" = "Darwin" ]; then
    open -a Docker
  fi
  echo "Waiting for Docker to start..."
  until docker info >/dev/null 2>&1; do
    sleep 2
  done
fi

files=(-f docker-compose.yml)
if [ -n "${OLLAMA_URL:-}" ]; then
  echo "Using Ollama at $OLLAMA_URL"
elif [ "$(uname)" = "Darwin" ] && curl -fsS -o /dev/null http://127.0.0.1:11434/api/tags 2>/dev/null; then
  echo "Using the Ollama application of this computer"
else
  echo "Using Ollama in a container"
  files+=(-f docker-compose.ollama.yml)
fi

scripts/keep-postgres-data.sh
docker compose "${files[@]}" up -d --build

echo
echo "Console: http://127.0.0.1:${CONSOLE_PORT:-8001}"
echo "Logs:    docker compose logs -f"
