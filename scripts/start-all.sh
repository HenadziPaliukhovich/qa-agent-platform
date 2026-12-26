#!/usr/bin/env bash
# Installs, starts or upgrades the whole stack. Run it again after `git pull` or a change in .env.
# The first run chooses the source of the model and writes it to .env as COMPOSE_FILE: the Ollama application
# on a Mac when it runs, because a container there has no GPU, otherwise Ollama in a container.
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

scripts/init-env.sh

if [ -z "${COMPOSE_FILE:-}" ] && ! grep -q '^COMPOSE_FILE=.' .env; then
  if [ -n "${OLLAMA_URL:-}" ] || grep -q '^OLLAMA_URL=.' .env; then
    echo "Using Ollama at OLLAMA_URL"
    files=docker-compose.yml
  elif [ "$(uname)" = "Darwin" ] && curl -fsS -o /dev/null http://127.0.0.1:11434/api/tags 2>/dev/null; then
    echo "Using the Ollama application of this computer"
    files=docker-compose.yml
  else
    echo "Using Ollama in a container"
    files=docker-compose.yml:docker-compose.ollama.yml
  fi
  echo "COMPOSE_FILE=$files" >>.env
fi

scripts/keep-postgres-data.sh
docker compose up -d --build --remove-orphans

echo "Waiting until the services are ready..."
if ! docker compose up -d --no-recreate --wait --wait-timeout 300 qa_task_api qa_orchestrator backup; then
  docker compose ps
  echo "Something did not start. See: docker compose logs" >&2
  exit 1
fi

echo
if [[ "${COMPOSE_FILE:-$(sed -n 's/^COMPOSE_FILE=//p' .env | tail -n 1)}" == *tailscale* ]]; then
  echo "Console: the address that \`tailscale serve status\` shows. The login does not work over http"
elif address="$(docker compose port qa_task_api 8001 2>/dev/null)" && [ "$address" != ":0" ]; then
  echo "Console: http://$address"
else
  echo "Console: https://$(sed -n 's/^DOMAIN=//p' .env)"
fi
echo "The first login: user admin, password ADMIN_PASSWORD from the file .env"
echo "Logs: docker compose logs -f"
