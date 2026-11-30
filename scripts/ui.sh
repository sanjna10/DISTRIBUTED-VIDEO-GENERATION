#!/usr/bin/env bash
# Start the real-time UI: FastAPI + Socket.IO on :8000 and the Next.js app on :3000.
# Needs Redis/MinIO (docker compose up -d) and workers (scripts/workers.sh) running.
#   scripts/ui.sh          development (hot reload)
#   scripts/ui.sh --prod   production build
set -euo pipefail
cd "$(dirname "$0")/.."

[ -d web/node_modules ] || (cd web && npm install)

uv run uvicorn mathvid.api:asgi --host 127.0.0.1 --port 8000 &
if [ "${1:-}" = "--prod" ]; then
  (cd web && npx next build && npx next start -p 3000) &
else
  (cd web && npx next dev -p 3000) &
fi

trap 'kill $(jobs -p) 2>/dev/null; wait' INT TERM
echo "UI: http://localhost:3000   API: http://localhost:8000/docs   (Ctrl-C to stop)"
wait
