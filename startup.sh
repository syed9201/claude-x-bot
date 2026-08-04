#!/usr/bin/env bash
# Build and start Claude X Bot via Docker Compose (Linux/macOS).
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -f .env ]; then
  echo "Missing .env file." >&2
  echo "Copy .env.production.example to .env and fill in your credentials first:" >&2
  echo "  cp .env.production.example .env" >&2
  exit 1
fi

echo "Starting Claude X Bot via Docker Compose..."
docker compose up -d --build

echo ""
echo "Claude X Bot is starting."
echo "  Status:    docker compose ps"
echo "  Logs:      docker compose logs -f claude-x-bot"
echo "  Dashboard: http://localhost:8000/dashboard"
echo "  Health:    http://localhost:8000/health"
