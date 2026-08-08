"""Detect Mac disk pressure that disappears after reboot (swap, snapshots, sparse disks)."""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from app.mac_disk import _fmt_bytes, _log, volume_stats
from app.paths import host_home, running_in_docker

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
HISTORY_FILE = DATA_DIR / "space_history.jsonl"
MAX_HISTORY = 2000
DROP_ALERT_BYTES = 10 * 1000**3  # 10 GB free-space drop between samples


def _sparse_file_info(path: Path) -> dict[str, Any] | None:
    if not path.exists() or not path.is_file():
        return None
    st = path.stat()
    logical = int(st.st_size)
    on_disk = int(st.st_blocks * 512)
    return {
        "path": str(path),
        "logical": logical,
        "logical_human": _fmt_bytes(logical),
        "on_disk": on_disk,
        "on_disk_human": _fmt_bytes(on_disk),
        "unallocated_sparse": max(0, logical - on_disk),
        "unallocated_sparse_human": _fmt_bytes(max(0, logical - on_disk)),
    }


def _swap_info() -> dict[str, Any]:
    if running_in_docker():
        return {
            "swap_total": 0,
            "swap_used": 0,
            "swap_free": 0,
            "swap_total_human": "—",
            "swap_used_human": "— (host-only)",
            "vm_volume_bytes": 0,
            "vm_volume_human": "— (host-only)",
            "swap_files": [],
            "sleepimage": 0,
            "sleepimage_human": "—",
            "limited_in_docker": True,
        }
    total = used = free = 0
    try:
        proc = subprocess.run(
            ["sysctl", "-n", "vm.swapusage"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        text = proc.stdout or ""
        # total = 6144.00M  used = 5289.88M  free = 854.12M
        def grab(label: str) -> int:
            m = re.search(rf"{label}\s*=\s*([\d.]+)([KMGT])", text, re.I)
            if not m:
                return 0
            n = float(m.group(1))
            unit = m.group(2).upper()
            mult = {"K": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4}
            return int(n * mult.get(unit, 1))

        total, used, free = grab("total"), grab("used"), grab("free")
    except (OSError, subprocess.TimeoutExpired) as exc:
        _log(f"swapusage failed: {exc}")

    vm_path = Path("/System/Volumes/VM")
    files: list[dict[str, Any]] = []
    vm_bytes = 0
    if vm_path.exists():
        try:
            for p in sorted(vm_path.iterdir()):
                if not p.is_file():
                    continue
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                vm_bytes += size
                files.append(
                    {
                        "name": p.name,
                        "size": size,
                        "size_human": _fmt_bytes(size),
                    }
                )
        except OSError:
            pass

    sleepimage = Path("/private/var/vm/sleepimage")
    sleep_size = sleepimage.stat().st_size if sleepimage.exists() else 0

    return {
        "swap_total": total,
        "swap_used": used,
        "swap_free": free,
        "swap_total_human": _fmt_bytes(total),
        "swap_used_human": _fmt_bytes(used),
        "vm_volume_bytes": vm_bytes,
        "vm_volume_human": _fmt_bytes(vm_bytes),
        "swap_files": files,
        "sleepimage": sleep_size,
        "sleepimage_human": _fmt_bytes(sleep_size),
    }


def _local_snapshots() -> dict[str, Any]:
    if running_in_docker():
        return {
            "count": 0,
            "names": [],
            "note": "Snapshot checks need macOS tmutil (unavailable inside the Linux container).",
            "limited_in_docker": True,
        }
    names: list[str] = []
    for mount in ("/", "/System/Volumes/Data"):
        try:
            proc = subprocess.run(
                ["tmutil", "listlocalsnapshots", mount],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("com.apple.TimeMachine"):
                names.append(line)
    # unique preserve order
    seen: set[str] = set()
    uniq = []
    for n in names:
        if n not in seen:
            seen.add(n)
            uniq.append(n)
    return {
        "count": len(uniq),
        "names": uniq[:40],
        "note": "Local TM snapshots often explain “full disk → reboot frees space.”",
    }


def _docker_raw() -> dict[str, Any] | None:
    path = (
        host_home()
        / "Library"
        / "Containers"
        / "com.docker.docker"
        / "Data"
        / "vms"
        / "0"
        / "data"
        / "Docker.raw"
    )
    info = _sparse_file_info(path)
    if not info:
        return None
    info["label"] = "Docker Desktop virtual disk (Docker.raw)"
    info["risk"] = (
        "Docker keeps a huge sparse file (often ~1 TB logical). "
        "As images/containers grow, on-disk size climbs and can eat free space. "
        "Stopping Docker / restarting macOS can make Storage look different, "
        "and pruning unused Docker data is what actually reclaims it."
    )
    return info


def _parallels_disks() -> list[dict[str, Any]]:
    root = host_home() / "Parallels"
    if not root.exists():
        return []
    out = []
    for pvm in root.glob("*.pvm"):
        size = 0
        try:
            proc = subprocess.run(
                ["du", "-sk", str(pvm)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            line = (proc.stdout or "").splitlines()
            if line:
                size = int(line[0].split()[0]) * 1024
        except Exception:
            continue
        out.append(
            {
                "name": pvm.name,
                "path": str(pvm),
                "on_disk": size,
                "on_disk_human": _fmt_bytes(size),
                "risk": "Parallels VM disks grow with Windows use and may not shrink after deletes inside the VM.",
            }
        )
    return out


def _append_history(sample: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with HISTORY_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(sample, separators=(",", ":")) + "\n")
    # Trim if huge
    try:
        lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines()
        if len(lines) > MAX_HISTORY:
            HISTORY_FILE.write_text("\n".join(lines[-MAX_HISTORY:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def read_history(limit: int = 288) -> list[dict[str, Any]]:
    """Default ~288 samples ≈ 24h at 5-min cadence, or whatever is stored."""
    if not HISTORY_FILE.exists():
        return []
    try:
        lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _drop_events(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events = []
    for prev, cur in zip(history, history[1:]):
        free_prev = prev.get("free") or 0
        free_cur = cur.get("free") or 0
        delta = free_prev - free_cur
        if delta >= DROP_ALERT_BYTES:
            events.append(
                {
                    "at": cur.get("ts_human") or cur.get("ts"),
                    "lost": delta,
                    "lost_human": _fmt_bytes(delta),
                    "free_before_human": _fmt_bytes(free_prev),
                    "free_after_human": _fmt_bytes(free_cur),
                    "swap_used_after": cur.get("swap_used"),
                    "swap_used_after_human": _fmt_bytes(cur.get("swap_used") or 0),
                    "docker_on_disk_after": cur.get("docker_on_disk"),
                    "docker_on_disk_after_human": _fmt_bytes(cur.get("docker_on_disk") or 0),
                    "snapshots_after": cur.get("snapshots"),
                }
            )
    return events[-20:]


def pressure_report(record: bool = True) -> dict[str, Any]:
    """Fast report aimed at 'disk full then reboot frees hundreds of GB'."""
    vol = volume_stats()
    swap = _swap_info()
    snaps = _local_snapshots()
    docker = _docker_raw()
    parallels = _parallels_disks()

    suspects: list[dict[str, Any]] = []

    # Rank suspects for the reboot pattern
    if snaps["count"] > 0:
        suspects.append(
            {
                "id": "snapshots",
                "severity": "high",
                "title": f"Local Time Machine snapshots ({snaps['count']})",
                "detail": (
                    "These commonly eat space and get purged on restart/maintenance, "
                    "which matches “hundreds of GB come back after reboot.”"
                ),
                "metric_human": f"{snaps['count']} snapshots",
                "bytes": None,
            }
        )
    else:
        suspects.append(
            {
                "id": "snapshots",
                "severity": "watch",
                "title": "Local Time Machine snapshots",
                "detail": "None right now — still worth watching; they appear when Time Machine runs.",
                "metric_human": "0 snapshots",
                "bytes": 0,
            }
        )

    if docker:
        sev = "high" if docker["on_disk"] >= 30 * 1000**3 else "medium"
        suspects.append(
            {
                "id": "docker_raw",
                "severity": sev,
                "title": "Docker.raw virtual disk",
                "detail": docker["risk"],
                "metric_human": (
                    f"{docker['on_disk_human']} on disk · "
                    f"{docker['logical_human']} logical (sparse)"
                ),
                "bytes": docker["on_disk"],
            }
        )

    swap_bytes = swap["swap_used"] or swap["vm_volume_bytes"]
    swap_sev = "high" if swap_bytes >= 16 * 1000**3 else ("medium" if swap_bytes >= 8 * 1000**3 else "watch")
    suspects.append(
        {
            "id": "swap",
            "severity": swap_sev,
            "title": "Memory swap / VM volume",
            "detail": (
                "macOS writes swap files under /System/Volumes/VM when RAM is tight "
                "(heavy Docker/Parallels loads do this). Those files often vanish after reboot, "
                "suddenly freeing many GB."
            ),
            "metric_human": (
                f"{swap['swap_used_human']} swap used · "
                f"VM volume {swap['vm_volume_human']} · "
                f"sleepimage {swap['sleepimage_human']}"
            ),
            "bytes": swap_bytes,
        }
    )

    for p in parallels:
        suspects.append(
            {
                "id": "parallels",
                "severity": "medium" if p["on_disk"] >= 40 * 1000**3 else "watch",
                "title": f"Parallels: {p['name']}",
                "detail": p["risk"],
                "metric_human": p["on_disk_human"],
                "bytes": p["on_disk"],
            }
        )

    sample = {
        "ts": time.time(),
        "ts_human": time.strftime("%Y-%m-%d %H:%M:%S"),
        "free": vol["free"],
        "used": vol["used"],
        "total": vol["total"],
        "used_percent": vol["used_percent"],
        "swap_used": swap["swap_used"],
        "vm_volume": swap["vm_volume_bytes"],
        "docker_on_disk": docker["on_disk"] if docker else None,
        "docker_logical": docker["logical"] if docker else None,
        "snapshots": snaps["count"],
    }
    if record:
        _append_history(sample)

    history = read_history(400)
    drops = _drop_events(history)

    explanation = (
        "When a Mac “runs out of space” and then gains hundreds of GB after a restart, "
        "it is usually not your Documents folder. Typical culprits: (1) local Time Machine "
        "snapshots, (2) swap files from RAM pressure, (3) Docker’s growing Docker.raw disk, "
        "or (4) Storage.app counting purgeable/sparse space oddly. This panel tracks those."
    )

    return {
        "volume": vol,
        "swap": swap,
        "snapshots": snaps,
        "docker_raw": docker,
        "parallels": parallels,
        "suspects": suspects,
        "drop_events": drops,
        "history": history[-96:],  # ~ for sparkline
        "explanation": explanation,
        "recorded_at": sample["ts_human"],
    }


def drop_events(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _drop_events(history)


def thin_local_snapshots() -> dict[str, Any]:
    """Ask macOS to purge local snapshots aggressively (safe-ish; may need a moment)."""
    try:
        # purge until ~100% free urgency — values per Apple tmutil docs
        proc = subprocess.run(
            ["tmutil", "thinlocalsnapshots", "/", "999999999999", "4"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        after = _local_snapshots()
        return {
            "ok": proc.returncode == 0,
            "stdout": (proc.stdout or "")[-2000:],
            "stderr": (proc.stderr or "")[-1000:],
            "snapshots_remaining": after["count"],
            "names": after["names"],
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}
