"""Detect Mac disk pressure that disappears after reboot (swap, snapshots, sparse disks)."""

from __future__ import annotations

import json
import os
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
    from app.paths import host_private_vm_path, host_vm_path, running_in_docker

    # Prefer host-written snapshot (Docker Desktop cannot mount /System/Volumes/VM).
    snap_path = Path(
        os.environ.get("HOST_SWAP_SNAPSHOT", "").strip()
        or str(ROOT / "data" / "host_swap.json")
    )
    if snap_path.is_file():
        try:
            age = time.time() - snap_path.stat().st_mtime
            data = json.loads(snap_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and age < 15 * 60:
                data = dict(data)
                data["snapshot_age_seconds"] = int(age)
                data["snapshot_path"] = str(snap_path)
                data.setdefault("limited_in_docker", False)
                return data
            if isinstance(data, dict):
                _log(f"host swap snapshot stale ({int(age)}s): {snap_path}")
        except Exception as exc:
            _log(f"host swap snapshot read failed: {exc}")

    total = used = free = 0
    sysctl_ok = False
    # sysctl only works on the Mac host (not inside the Linux container).
    if not running_in_docker():
        try:
            proc = subprocess.run(
                ["sysctl", "-n", "vm.swapusage"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            text = proc.stdout or ""

            def grab(label: str) -> int:
                m = re.search(rf"{label}\s*=\s*([\d.]+)([KMGT])", text, re.I)
                if not m:
                    return 0
                n = float(m.group(1))
                unit = m.group(2).upper()
                mult = {"K": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4}
                return int(n * mult.get(unit, 1))

            total, used, free = grab("total"), grab("used"), grab("free")
            sysctl_ok = True
        except (OSError, subprocess.TimeoutExpired) as exc:
            _log(f"swapusage failed: {exc}")

    vm_path = host_vm_path()
    files: list[dict[str, Any]] = []
    vm_bytes = 0
    if vm_path.exists():
        try:
            for p in sorted(vm_path.iterdir()):
                if not p.is_file():
                    continue
                try:
                    size = int(p.stat().st_size)
                except OSError:
                    continue
                vm_bytes += size
                files.append(
                    {
                        "name": p.name,
                        "path": str(p),
                        "size": size,
                        "size_human": _fmt_bytes(size),
                    }
                )
        except OSError as exc:
            _log(f"VM volume list failed ({vm_path}): {exc}")

    sleep_root = host_private_vm_path()
    sleepimage = sleep_root / "sleepimage"
    try:
        sleep_size = int(sleepimage.stat().st_size) if sleepimage.exists() else 0
    except OSError:
        sleep_size = 0

    # Inside Docker, sysctl is unavailable — treat on-disk swapfiles as used.
    if not sysctl_ok and vm_bytes:
        used = vm_bytes
        total = max(total, vm_bytes)
        free = max(0, total - used)

    limited = running_in_docker() and not vm_path.exists() and not files
    return {
        "swap_total": total,
        "swap_used": used,
        "swap_free": free,
        "swap_total_human": _fmt_bytes(total) if total else "—",
        "swap_used_human": _fmt_bytes(used) if (used or vm_bytes) else "—",
        "vm_volume_path": str(vm_path),
        "vm_volume_bytes": vm_bytes,
        "vm_volume_human": _fmt_bytes(vm_bytes),
        "swap_files": files,
        "sleepimage": sleep_size,
        "sleepimage_human": _fmt_bytes(sleep_size),
        "sleepimage_path": str(sleepimage),
        "sysctl_ok": sysctl_ok,
        "limited_in_docker": limited,
        "note": (
            "macOS stores compressed memory swap under /System/Volumes/VM. "
            "These files grow when RAM is tight (Docker + Parallels are common) "
            "and often shrink or disappear after a reboot — which looks like "
            "vanishing / returning free space."
            + (
                " Run scripts/host_swap_poll.sh on the Mac so the container can see live sizes."
                if limited
                else ""
            )
        ),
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

    swap_bytes = int(swap.get("vm_volume_bytes") or 0) or int(swap.get("swap_used") or 0)
    sleep_bytes = int(swap.get("sleepimage") or 0)
    swap_on_disk = swap_bytes + sleep_bytes
    swap_sev = (
        "high"
        if swap_on_disk >= 16 * 1000**3
        else ("medium" if swap_on_disk >= 4 * 1000**3 else "watch")
    )
    file_bits = ", ".join(
        f"{f.get('name')} {f.get('size_human')}" for f in (swap.get("swap_files") or [])[:6]
    )
    if swap.get("limited_in_docker"):
        swap_detail = (
            "VM volume is not mounted into the container — rebuild with "
            "/System/Volumes/VM bound to see live swapfile sizes."
        )
    else:
        swap_detail = str(swap.get("note") or "")
        if file_bits:
            swap_detail += f" Files now: {file_bits}."
        if sleep_bytes:
            swap_detail += f" sleepimage is {swap.get('sleepimage_human')}."
    suspects.append(
        {
            "id": "swap",
            "severity": swap_sev,
            "title": "Memory swap / VM volume",
            "detail": swap_detail,
            "metric_human": (
                f"VM volume {swap.get('vm_volume_human') or '—'} on disk · "
                f"swap {swap.get('swap_used_human') or '—'} · "
                f"sleepimage {swap.get('sleepimage_human') or '—'}"
            ),
            "bytes": swap_on_disk,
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

    accounting_rows: list[dict[str, Any]] = []
    if parallels:
        p_sum = sum(int(p.get("on_disk") or 0) for p in parallels)
        accounting_rows.append(
            {
                "id": "parallels",
                "label": "Parallels VMs",
                "bytes": p_sum,
                "bytes_human": _fmt_bytes(p_sum),
                "note": f"{len(parallels)} .pvm package(s) under ~/Parallels",
            }
        )
    if docker:
        accounting_rows.append(
            {
                "id": "docker_raw",
                "label": "Docker.raw (on disk)",
                "bytes": docker["on_disk"],
                "bytes_human": docker["on_disk_human"],
                "note": f"Logical sparse size {docker['logical_human']}",
            }
        )
    if swap_on_disk:
        accounting_rows.append(
            {
                "id": "swap_vm",
                "label": "Memory swap / VM volume",
                "bytes": swap_on_disk,
                "bytes_human": _fmt_bytes(swap_on_disk),
                "note": (
                    f"{len(swap.get('swap_files') or [])} file(s) under "
                    f"{swap.get('vm_volume_path') or '/System/Volumes/VM'}"
                ),
            }
        )
    # Quick known folders that often dwarf “space hogs” when Library is skipped.
    home = host_home()
    # Prefer host snapshot folders (Library / Applications) over in-container du.
    seen_labels = {str(r.get("label") or "") for r in accounting_rows}
    for folder in swap.get("folders") or []:
        if not isinstance(folder, dict):
            continue
        label = str(folder.get("label") or "")
        if not label or label in seen_labels:
            continue
        try:
            size = int(folder.get("bytes") or 0)
        except (TypeError, ValueError):
            continue
        if size < 500 * 1000**2:
            continue
        accounting_rows.append(
            {
                "id": folder.get("id") or label.lower().replace(" ", "_"),
                "label": label,
                "bytes": size,
                "bytes_human": folder.get("bytes_human") or _fmt_bytes(size),
                "note": folder.get("note") or "",
            }
        )
        seen_labels.add(label)

    # Fallback in-container dus when host snapshot has no folder list yet.
    if not (swap.get("folders") or []):
        for label, path, timeout in (
            ("User Library", home / "Library", 45.0),
            ("Applications", Path("/Applications"), 20.0),
        ):
            if not path.exists() or label in seen_labels:
                continue
            try:
                proc = subprocess.run(
                    ["du", "-skx", str(path)],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                line = (proc.stdout or "").splitlines()
                if not line:
                    continue
                size = int(line[0].split()[0]) * 1024
            except Exception as exc:
                _log(f"accounting du {path}: {exc}")
                continue
            if size < 500 * 1000**2:
                continue
            accounting_rows.append(
                {
                    "id": label.lower().replace(" ", "_"),
                    "label": label,
                    "bytes": size,
                    "bytes_human": _fmt_bytes(size),
                    "note": str(path),
                }
            )


    accounted = sum(int(r.get("bytes") or 0) for r in accounting_rows)
    used = int(vol.get("used") or 0)
    unexplained = max(0, used - accounted)
    accounting_rows.sort(key=lambda r: -int(r.get("bytes") or 0))
    accounting = {
        "disk_used": used,
        "disk_used_human": vol.get("used_human"),
        "disk_free": vol.get("free"),
        "disk_free_human": vol.get("free_human"),
        "accounted": accounted,
        "accounted_human": _fmt_bytes(accounted),
        "unexplained": unexplained,
        "unexplained_human": _fmt_bytes(unexplained),
        "rows": accounting_rows,
        "note": (
            "“Unexplained” is everything still outside these buckets "
            "(system Data volume, other users, iCloud/local caches, Photos, "
            "Xcode derived data, etc.). Swap/VM above is the reboot-sensitive piece."
        ),
    }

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
        "snapshots, (2) swap files from RAM pressure under /System/Volumes/VM, "
        "(3) Docker’s growing Docker.raw disk, or (4) Storage.app counting purgeable/"
        "sparse space oddly. This panel tracks those — and shows an accounting gap vs "
        "folder scans so you can see what “Likely space hogs” is still missing."
    )

    return {
        "volume": vol,
        "swap": swap,
        "snapshots": snaps,
        "docker_raw": docker,
        "parallels": parallels,
        "suspects": suspects,
        "accounting": accounting,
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
