"""Send Mac disk alerts to ntfy.sh."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from app.mac_disk import _fmt_bytes, _log

NTFY_URL = os.environ.get("NTFY_URL", "https://ntfy.sh/Mac-ServerMonitor").rstrip("/")
STATE_FILE = Path(__file__).resolve().parent.parent / "data" / "ntfy_alert_state.json"

# Stricter thresholds (user choice)
FREE_BYTES_WARN = 40 * 1024**3  # < 40 GiB free
FREE_PCT_WARN = 15.0  # < 15% free
DROP_WINDOW_SEC = 15 * 60  # ~15 minutes
DROP_BYTES_ALARM = 10 * 1024**3  # lose ≥ 10 GiB in window

# Don't spam the same alert family
COOLDOWN_SEC = {
    "low_space": 45 * 60,
    "vanishing": 30 * 60,
    "critical_space": 20 * 60,
}


def _load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {"last": {}}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"last": {}}


def _save_state(state: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def send_ntfy(
    message: str,
    *,
    title: str = "Mac Disk Monitor",
    priority: str = "high",
    tags: str = "warning,floppy_disk",
) -> dict[str, Any]:
    """POST a notification to ntfy.sh/Mac-ServerMonitor."""
    data = message.encode("utf-8")
    req = urllib.request.Request(
        NTFY_URL,
        data=data,
        method="POST",
        headers={
            "Title": title,
            "Priority": priority,
            "Tags": tags,
            "Content-Type": "text/plain; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            _log(f"ntfy ok status={resp.status} title={title!r}")
            return {"ok": True, "status": resp.status, "body": body[:500]}
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", errors="replace")
        _log(f"ntfy HTTPError {exc.code}: {err[:300]}")
        return {"ok": False, "error": f"HTTP {exc.code}: {err[:300]}"}
    except Exception as exc:
        _log(f"ntfy failed: {exc}")
        return {"ok": False, "error": str(exc)}


def _cooled_down(state: dict[str, Any], key: str) -> bool:
    last = (state.get("last") or {}).get(key) or 0
    return (time.time() - float(last)) >= COOLDOWN_SEC.get(key, 30 * 60)


def _mark_sent(state: dict[str, Any], key: str) -> None:
    state.setdefault("last", {})[key] = time.time()
    _save_state(state)


def evaluate_and_notify(pressure: dict[str, Any]) -> list[dict[str, Any]]:
    """Inspect pressure report / history; send ntfy if alarming. Returns actions taken."""
    vol = pressure.get("volume") or {}
    free = int(vol.get("free") or 0)
    pct_used = float(vol.get("used_percent") or 0)
    pct_free = 100.0 - pct_used
    free_human = vol.get("free_human") or _fmt_bytes(free)

    history = pressure.get("history") or []
    docker = pressure.get("docker_raw") or {}
    swap = pressure.get("swap") or {}
    snaps = pressure.get("snapshots") or {}

    suspect_bits = []
    if docker.get("on_disk_human"):
        suspect_bits.append(f"Docker.raw {docker.get('on_disk_human')} on disk")
    if swap.get("swap_used_human"):
        suspect_bits.append(f"swap {swap.get('swap_used_human')}")
    if snaps.get("count"):
        suspect_bits.append(f"{snaps.get('count')} local snapshots")
    suspects_line = "; ".join(suspect_bits) if suspect_bits else "see monitor for suspects"

    # Free-space drop over ~15 minutes
    now_ts = time.time()
    window_start = now_ts - DROP_WINDOW_SEC
    baseline = None
    for sample in history:
        ts = float(sample.get("ts") or 0)
        if ts >= window_start:
            baseline = sample
            break
    if baseline is None and len(history) >= 2:
        baseline = history[0]

    lost = 0
    if baseline is not None:
        lost = max(0, int(baseline.get("free") or 0) - free)

    actions: list[dict[str, Any]] = []
    state = _load_state()

    # Critical / low free space
    low = free < FREE_BYTES_WARN or pct_free < FREE_PCT_WARN
    critical = free < 15 * 1024**3 or pct_free < 5.0
    if low:
        key = "critical_space" if critical else "low_space"
        if _cooled_down(state, key):
            title = "Critical: Mac almost out of disk" if critical else "Mac disk space low"
            priority = "urgent" if critical else "high"
            msg = (
                f"Only {free_human} free ({pct_free:.1f}% free).\n"
                f"Thresholds: <40 GB or <15%.\n"
                f"Suspects: {suspects_line}\n"
                f"Open Disk & Docker Monitor → Mac Disk."
            )
            result = send_ntfy(msg, title=title, priority=priority, tags="rotating_light,floppy_disk")
            if result.get("ok"):
                _mark_sent(state, key)
            actions.append({"type": key, **result})
        else:
            actions.append({"type": key, "ok": False, "skipped": "cooldown"})

    # Vanishing at an alarming rate
    if lost >= DROP_BYTES_ALARM:
        if _cooled_down(state, "vanishing"):
            title = "Mac disk space vanishing fast"
            msg = (
                f"Lost {_fmt_bytes(lost)} free space in ~15 minutes.\n"
                f"Now {free_human} free ({pct_free:.1f}% free).\n"
                f"Suspects: {suspects_line}\n"
                f"This matches the “space disappears until reboot” pattern."
            )
            result = send_ntfy(msg, title=title, priority="high", tags="chart_with_downwards_trend,warning")
            if result.get("ok"):
                _mark_sent(state, "vanishing")
            actions.append({"type": "vanishing", "lost": lost, **result})
        else:
            actions.append({"type": "vanishing", "ok": False, "skipped": "cooldown", "lost": lost})

    return actions
