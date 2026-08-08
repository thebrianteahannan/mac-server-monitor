"""Background watcher: sample disk pressure and notify via ntfy when alarming."""

from __future__ import annotations

import threading
import time
from typing import Any

from app import mac_pressure as mp
from app import ntfy_alerts as alerts
from app.mac_disk import _log

_POLL_SEC = 120  # every 2 minutes
_stop = threading.Event()
_thread: threading.Thread | None = None
_last_run: dict[str, Any] = {"at": None, "actions": []}


def _loop() -> None:
    _log("disk watcher started")
    # Small delay so server finishes startup
    _stop.wait(5)
    while not _stop.is_set():
        try:
            pressure = mp.pressure_report(record=True)
            actions = alerts.evaluate_and_notify(pressure)
            _last_run["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _last_run["actions"] = actions
            if actions:
                _log(f"watcher notify actions={actions}")
            else:
                vol = pressure.get("volume") or {}
                _log(
                    f"watcher ok free={vol.get('free_human')} "
                    f"used={vol.get('used_percent')}%"
                )
        except Exception as exc:
            _log(f"watcher error: {exc}")
        _stop.wait(_POLL_SEC)
    _log("disk watcher stopped")


def start_watcher() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="disk-watcher", daemon=True)
    _thread.start()


def stop_watcher() -> None:
    _stop.set()


def watcher_status() -> dict[str, Any]:
    return {
        "running": bool(_thread and _thread.is_alive()),
        "poll_seconds": _POLL_SEC,
        "last_run": _last_run.get("at"),
        "last_actions": _last_run.get("actions") or [],
        "ntfy": alerts.NTFY_URL,
        "thresholds": {
            "free_bytes_warn": alerts.FREE_BYTES_WARN,
            "free_pct_warn": alerts.FREE_PCT_WARN,
            "drop_window_sec": alerts.DROP_WINDOW_SEC,
            "drop_bytes_alarm": alerts.DROP_BYTES_ALARM,
        },
    }
