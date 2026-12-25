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

mkdir -p data
# Docker Desktop cannot mount /System/Volumes/VM — snapshot swap sizes on the host.
/usr/bin/python3 scripts/host_swap_snapshot.py || true
if ! pgrep -f "scripts/host_swap_poll.sh" >/dev/null 2>&1; then
  nohup bash scripts/host_swap_poll.sh >/tmp/disk-monitor-swap-poll.log 2>&1 &
  echo "Started host swap poller (pid $!)"
fi

docker compose up -d --build
echo
echo "disk-monitor is up (restart: unless-stopped)"
echo "Dashboard: http://127.0.0.1:8787"
echo "Logs:      docker compose logs -f disk-monitor"
echo "Stop:      docker compose down"
echo "Swap poll: /tmp/disk-monitor-swap-poll.log"
