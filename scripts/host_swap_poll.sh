#!/usr/bin/env bash
# Refresh Mac swap / VM volume snapshot every 60s for the Docker monitor.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p data
while true; do
  /usr/bin/python3 "$ROOT/scripts/host_swap_snapshot.py" || true
  sleep 60
done
