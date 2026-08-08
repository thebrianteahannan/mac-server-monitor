"""Resolve Mac host paths when running in Docker vs on the host."""

from __future__ import annotations

import os
from pathlib import Path


def host_home() -> Path:
    """User home on the Mac. In Docker, set HOST_HOME to the bind-mounted home."""
    override = os.environ.get("HOST_HOME", "").strip()
    if override:
        return Path(override)
    return Path.home()


def disk_measure_path() -> str:
    """Path used for free/used disk stats (must live on the Mac data volume)."""
    override = os.environ.get("HOST_DISK_PATH", "").strip()
    if override and Path(override).exists():
        return override
    home = host_home()
    if home.exists():
        return str(home)
    for candidate in ("/System/Volumes/Data", "/"):
        if Path(candidate).exists():
            return candidate
    return str(home)


def running_in_docker() -> bool:
    return Path("/.dockerenv").exists() or bool(os.environ.get("HOST_HOME"))
