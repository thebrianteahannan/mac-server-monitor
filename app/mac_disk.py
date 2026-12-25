"""Mac disk usage overview for the monitor dashboard."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from app.paths import disk_measure_path, host_home

_CACHE: dict[str, Any] = {"overview": None, "overview_at": 0.0, "scans": {}}
_OVERVIEW_TTL = 60.0
_SCAN_TTL = 90.0
MIN_LIST_BYTES = 50 * 1024 * 1024  # hide anything ≤ 50 MB


def _above_min(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [i for i in items if (i.get("size") or 0) > MIN_LIST_BYTES]


def _fmt_bytes(n: int | float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1000
    return f"{n:.1f} PB"


def _log(msg: str) -> None:
    print(f"[mac_disk {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def volume_stats() -> dict[str, Any]:
    """Instant free/used stats (no directory walking)."""
    path = disk_measure_path()
    usage = shutil.disk_usage(path)
    total, used, free = usage.total, usage.used, usage.free
    pct = (used / total * 100) if total else 0
    return {
        "mount": path,
        "total": total,
        "used": used,
        "free": free,
        "total_human": _fmt_bytes(total),
        "used_human": _fmt_bytes(used),
        "free_human": _fmt_bytes(free),
        "used_percent": round(pct, 1),
    }


def _du_bytes(path: Path, timeout: float = 8.0) -> int | None:
    if not path.exists():
        return None
    t0 = time.time()
    try:
        proc = subprocess.run(
            ["du", "-skx", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        _log(f"TIMEOUT du {path} after {timeout}s")
        return None
    except OSError as exc:
        _log(f"ERROR du {path}: {exc}")
        return None

    line = (proc.stdout or "").strip().splitlines()
    elapsed = time.time() - t0
    if not line:
        _log(f"empty du {path} ({elapsed:.1f}s rc={proc.returncode})")
        return None
    first = line[-1].split("\t", 1)[0].split()[0]
    try:
        size = int(first) * 1024
    except ValueError:
        return None
    _log(f"ok du {path.name}: {_fmt_bytes(size)} in {elapsed:.1f}s")
    return size


def _du_depth1(path: Path, timeout: float = 20.0) -> list[dict[str, Any]]:
    """One `du -d 1` for children — much faster than N separate dus."""
    if not path.exists() or not path.is_dir():
        return []
    t0 = time.time()
    try:
        proc = subprocess.run(
            ["du", "-dkx", "-d", "1", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        _log(f"TIMEOUT du -d1 {path} after {timeout}s")
        return []
    except OSError as exc:
        _log(f"ERROR du -d1 {path}: {exc}")
        return []

    items: list[dict[str, Any]] = []
    root = str(path)
    for line in (proc.stdout or "").splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        try:
            kb = int(parts[0].strip().split()[0])
        except ValueError:
            continue
        p = Path(parts[1].strip())
        if str(p) == root:
            continue
        items.append(_entry(p, kb * 1024))
    items.sort(key=lambda x: -x["size"])
    _log(f"du -d1 {path}: {len(items)} children in {time.time() - t0:.1f}s")
    return items


def _entry(path: Path, size: int) -> dict[str, Any]:
    home = host_home()
    try:
        display = str(path.relative_to(home))
        display = f"~/{display}" if display != "." else "~"
    except ValueError:
        display = str(path)
    return {
        "path": str(path),
        "name": path.name or str(path),
        "display": display,
        "size": size,
        "size_human": _fmt_bytes(size),
        "is_dir": path.is_dir(),
    }


def _hotspot_candidates() -> list[tuple[Path, str]]:
    home = host_home()
    # Avoid scanning all of ~/Library/Containers (very slow); Docker path is enough.
    return [
        (home / "Library", "User Library"),
        (home / "Parallels", "Parallels VMs"),
        (home / "Library" / "Parallels", "Parallels VMs (Library)"),
        (home / "Library" / "Containers" / "com.docker.docker", "Docker Desktop data"),
        (home / "Library" / "Group Containers" / "group.com.docker", "Docker group data"),
        (home / "Library" / "Application Support", "Application Support"),
        (home / "Library" / "Caches", "User caches"),
        (home / "Library" / "Developer", "Xcode / Developer"),
        (home / "Downloads", "Downloads"),
        (home / "Documents", "Documents"),
        (home / "Desktop", "Desktop"),
        (home / "Movies", "Movies"),
        (home / "Music", "Music"),
        (home / "Pictures", "Pictures"),
        (Path("/Applications"), "Applications"),
        (Path("/opt/homebrew"), "Homebrew"),
        (Path("/usr/local"), "/usr/local"),
    ]


def _scan_hotspots() -> list[dict[str, Any]]:
    candidates = [(p, label) for p, label in _hotspot_candidates() if p.exists()]
    items: list[dict[str, Any]] = []

    def work(pair: tuple[Path, str]) -> dict[str, Any] | None:
        path, label = pair
        size = _du_bytes(path, timeout=10.0)
        if size is None:
            return None
        item = _entry(path, size)
        item["label"] = label
        return item

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(work, c) for c in candidates]
        for fut in as_completed(futures):
            try:
                item = fut.result()
            except Exception as exc:
                _log(f"hotspot worker error: {exc}")
                continue
            if item:
                items.append(item)

    items.sort(key=lambda x: -x["size"])
    return items


def overview(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if (
        not force
        and _CACHE["overview"] is not None
        and now - float(_CACHE["overview_at"]) < _OVERVIEW_TTL
    ):
        cached = dict(_CACHE["overview"])
        cached["cached"] = True
        return cached

    t0 = time.time()
    _log(f"overview start force={force}")
    volume = volume_stats()

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_hot = pool.submit(_scan_hotspots)
        fut_home = pool.submit(_du_depth1, host_home(), 25.0)
        hotspots = _above_min(fut_hot.result())
        home_children = _above_min(fut_home.result())[:30]

    alerts = []
    if volume["used_percent"] >= 90:
        alerts.append("Disk is critically full (≥90% used).")
    elif volume["used_percent"] >= 80:
        alerts.append("Disk is getting tight (≥80% used).")
    docker_hs = next((h for h in hotspots if "Docker" in h.get("label", "")), None)
    if docker_hs and docker_hs["size"] >= 20 * 1000**3:
        alerts.append(f"Docker Desktop data is large ({docker_hs['size_human']}).")

    result = {
        "volume": volume,
        "hotspots": hotspots,
        "home_children": home_children,
        "home": str(host_home()),
        "alerts": alerts,
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_seconds": round(time.time() - t0, 1),
        "cached": False,
    }
    _CACHE["overview"] = result
    _CACHE["overview_at"] = now
    _log(f"overview done in {result['elapsed_seconds']}s")
    return result


def scan_path(path_str: str, force: bool = False) -> dict[str, Any]:
    """Drill into a directory; only allow paths under home + a few system roots."""
    home = host_home().resolve()
    allowed_roots = [
        home,
        Path("/Applications").resolve(),
        Path("/opt/homebrew").resolve(),
        Path("/usr/local").resolve(),
    ]
    raw = Path(os.path.expanduser(path_str)).resolve()

    def _is_allowed(target: Path) -> bool:
        for root in allowed_roots:
            if target == root:
                return True
            try:
                target.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    if not _is_allowed(raw):
        raise PermissionError("Path is outside allowed scan roots")
    if not raw.exists():
        raise FileNotFoundError(f"Path not found: {raw}")
    if not raw.is_dir():
        raise NotADirectoryError(f"Not a directory: {raw}")

    cache_key = str(raw)
    now = time.time()
    cached = _CACHE["scans"].get(cache_key)
    if not force and cached and now - cached["at"] < _SCAN_TTL:
        return {**cached["data"], "cached": True}

    _log(f"scan_path {raw}")
    children = _above_min(_du_depth1(raw, timeout=30.0))
    data = {
        "path": str(raw),
        "display": _entry(raw, 0)["display"],
        "children": children[:60],
        "total_children": len(children),
        "min_bytes": MIN_LIST_BYTES,
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cached": False,
    }
    _CACHE["scans"][cache_key] = {"at": now, "data": data}
    return data
