#!/usr/bin/env python3
"""Write Mac swap / VM + big-folder stats for the Docker disk monitor.

Docker Desktop cannot bind-mount /System/Volumes/VM, and /Applications is
outside the home mount — this host script fills those gaps.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "host_swap.json"
VM = Path("/System/Volumes/VM")
SLEEP = Path("/private/var/vm/sleepimage")
HOME = Path.home()


def _fmt_bytes(n: int | float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1000
    return f"{n:.1f} PB"


def _sysctl_swap() -> tuple[int, int, int]:
    try:
        text = subprocess.check_output(
            ["sysctl", "-n", "vm.swapusage"], text=True, timeout=5
        )
    except Exception:
        return 0, 0, 0

    def grab(label: str) -> int:
        m = re.search(rf"{label}\s*=\s*([\d.]+)([KMGT])", text, re.I)
        if not m:
            return 0
        n = float(m.group(1))
        unit = m.group(2).upper()
        mult = {"K": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4}
        return int(n * mult.get(unit, 1))

    return grab("total"), grab("used"), grab("free")


def _du(path: Path, timeout: float = 60.0) -> int | None:
    if not path.exists():
        return None
    try:
        proc = subprocess.run(
            ["du", "-skx", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        line = (proc.stdout or "").splitlines()
        if not line:
            return None
        return int(line[0].split()[0]) * 1024
    except Exception:
        return None


def snapshot() -> dict:
    total, used, free = _sysctl_swap()
    files = []
    vm_bytes = 0
    if VM.exists():
        for p in sorted(VM.iterdir()):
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
    sleep_size = int(SLEEP.stat().st_size) if SLEEP.exists() else 0
    if not used and vm_bytes:
        used = vm_bytes
        total = max(total, vm_bytes)
        free = max(0, total - used)

    folders = []
    for label, path, timeout in (
        ("User Library", HOME / "Library", 90.0),
        ("Applications", Path("/Applications"), 30.0),
        ("Documents", HOME / "Documents", 45.0),
        ("Downloads", HOME / "Downloads", 30.0),
    ):
        size = _du(path, timeout=timeout)
        if size is None or size < 500 * 1000**2:
            continue
        folders.append(
            {
                "id": label.lower().replace(" ", "_"),
                "label": label,
                "bytes": size,
                "bytes_human": _fmt_bytes(size),
                "note": str(path),
            }
        )

    return {
        "ts": time.time(),
        "ts_human": time.strftime("%Y-%m-%d %H:%M:%S"),
        "swap_total": total,
        "swap_used": used,
        "swap_free": free,
        "swap_total_human": _fmt_bytes(total) if total else "—",
        "swap_used_human": _fmt_bytes(used) if used else "—",
        "vm_volume_path": str(VM),
        "vm_volume_bytes": vm_bytes,
        "vm_volume_human": _fmt_bytes(vm_bytes),
        "swap_files": files,
        "sleepimage": sleep_size,
        "sleepimage_human": _fmt_bytes(sleep_size),
        "sleepimage_path": str(SLEEP),
        "sysctl_ok": bool(total or used),
        "limited_in_docker": False,
        "source": "host_snapshot",
        "folders": folders,
        "note": (
            "macOS stores compressed memory swap under /System/Volumes/VM. "
            "These files grow when RAM is tight (Docker + Parallels are common) "
            "and often shrink or disappear after a reboot — which looks like "
            "vanishing / returning free space."
        ),
    }


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    data = snapshot()
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    print(
        f"wrote {OUT} · VM {data['vm_volume_human']} · "
        f"swap {data['swap_used_human']} · {len(data['swap_files'])} files · "
        f"{len(data['folders'])} folders",
        flush=True,
    )


if __name__ == "__main__":
    main()
