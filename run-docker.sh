#!/usr/bin/env bash
# Start the always-on Docker service (watcher + dashboard).
set -euo pipefail
cd "$(dirname "$0")"

# Free port 8787 if a local uvicorn is still bound
if lsof -ti:8787 >/dev/null 2>&1; then
  echo "Stopping process(es) on port 8787…"
  kill $(lsof -ti:8787) 2>/dev/null || true
  sleep 1
fi

docker compose up -d --build
echo
echo "disk-monitor is up (restart: unless-stopped)"
echo "Dashboard: http://127.0.0.1:8787"
echo "Logs:      docker compose logs -f disk-monitor"
echo "Stop:      docker compose down"
