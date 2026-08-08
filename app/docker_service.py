"""Docker Engine helpers for the monitor dashboard."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import docker
from docker.errors import APIError, DockerException, NotFound


def get_client() -> docker.DockerClient:
    return docker.from_env()


def _fmt_bytes(n: int | float | None) -> str:
    """Format bytes using decimal units to match `docker system df`."""
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1000
    return f"{n:.1f} PB"


def _ago(ts: int | float | None) -> str:
    if not ts:
        return "—"
    created = datetime.fromtimestamp(ts, tz=timezone.utc)
    delta = datetime.now(timezone.utc) - created
    secs = int(delta.total_seconds())
    if secs < 60:
        return f"{secs}s ago"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def connection_ok() -> dict[str, Any]:
    try:
        client = get_client()
        info = client.info()
        return {
            "ok": True,
            "name": info.get("Name", "docker"),
            "server_version": info.get("ServerVersion"),
            "os": info.get("OperatingSystem"),
            "cpus": info.get("NCPU"),
            "memory": _fmt_bytes(info.get("MemTotal")),
        }
    except DockerException as exc:
        return {"ok": False, "error": str(exc)}


def disk_usage() -> dict[str, Any]:
    """Prefer CLI totals (shared layers counted once); fall back to API math."""
    try:
        return _disk_usage_cli()
    except Exception:
        return _disk_usage_api()


def _parse_cli_size(text: str) -> int:
    """Parse sizes like '12.76GB (46%)' or '845.1MB' into bytes."""
    import re

    m = re.match(r"([\d.]+)\s*([KMGT]?B)", (text or "").strip(), re.I)
    if not m:
        return 0
    n = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}
    return int(n * mult.get(unit, 1))


def _disk_usage_cli() -> dict[str, Any]:
    import json
    import subprocess

    proc = subprocess.run(
        ["docker", "system", "df", "--format", "{{json .}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    layers = []
    notes = {
        "Images": "shared layers counted once",
        "Containers": "writable layer size",
        "Local Volumes": "unused volumes",
        "Build Cache": "safe to prune when idle",
    }
    type_map = {
        "Images": "Images",
        "Containers": "Containers",
        "Local Volumes": "Volumes",
        "Build Cache": "Build Cache",
    }
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        raw_type = row.get("Type") or ""
        label = type_map.get(raw_type, raw_type)
        size = _parse_cli_size(row.get("Size") or "0B")
        reclaimable = _parse_cli_size((row.get("Reclaimable") or "0B").split("(")[0])
        layers.append(
            {
                "type": label,
                "total": int(row.get("TotalCount") or 0),
                "active": int(row.get("Active") or 0),
                "size": size,
                "size_human": _fmt_bytes(size),
                "reclaimable": reclaimable,
                "reclaimable_human": _fmt_bytes(reclaimable),
                "note": notes.get(raw_type, ""),
            }
        )

    size_total = sum(l["size"] for l in layers)
    reclaim_total = sum(l["reclaimable"] for l in layers)
    return {
        "layers": layers,
        "total_size": size_total,
        "total_size_human": _fmt_bytes(size_total),
        "total_reclaimable": reclaim_total,
        "total_reclaimable_human": _fmt_bytes(reclaim_total),
    }


def _disk_usage_api() -> dict[str, Any]:
    client = get_client()
    df = client.df()

    images = df.get("Images") or []
    containers = df.get("Containers") or []
    volumes = df.get("Volumes") or []
    build_cache = df.get("BuildCache") or []

    # LayersSize counts image content once (preferred); else unique-ish estimate
    img_size = df.get("LayersSize") or sum(
        (i.get("Size", 0) or 0) - (i.get("SharedSize", 0) or 0) for i in images
    )
    img_reclaim = sum(
        (i.get("Size", 0) or 0) - (i.get("SharedSize", 0) or 0)
        for i in images
        if (i.get("Containers") or 0) == 0
    )

    ctr_size = sum(c.get("SizeRw", 0) or 0 for c in containers)
    ctr_reclaim = sum(
        c.get("SizeRw", 0) or 0 for c in containers if (c.get("State") or "") != "running"
    )

    vol_size = sum((v.get("UsageData") or {}).get("Size", 0) or 0 for v in volumes)
    vol_reclaim = sum(
        (v.get("UsageData") or {}).get("Size", 0) or 0
        for v in volumes
        if (v.get("UsageData") or {}).get("RefCount", 0) == 0
    )

    cache_size = sum(b.get("Size", 0) or 0 for b in build_cache)
    cache_reclaim = sum(
        b.get("Size", 0) or 0 for b in build_cache if not b.get("InUse") and not b.get("Shared")
    )

    layers = [
        {
            "type": "Images",
            "total": len(images),
            "active": sum(1 for i in images if (i.get("Containers") or 0) > 0),
            "size": img_size,
            "size_human": _fmt_bytes(img_size),
            "reclaimable": img_reclaim,
            "reclaimable_human": _fmt_bytes(img_reclaim),
            "note": "shared layers counted once",
        },
        {
            "type": "Containers",
            "total": len(containers),
            "active": sum(1 for c in containers if (c.get("State") or "") == "running"),
            "size": ctr_size,
            "size_human": _fmt_bytes(ctr_size),
            "reclaimable": ctr_reclaim,
            "reclaimable_human": _fmt_bytes(ctr_reclaim),
            "note": "writable layer size",
        },
        {
            "type": "Volumes",
            "total": len(volumes),
            "active": sum(1 for v in volumes if (v.get("UsageData") or {}).get("RefCount", 0) > 0),
            "size": vol_size,
            "size_human": _fmt_bytes(vol_size),
            "reclaimable": vol_reclaim,
            "reclaimable_human": _fmt_bytes(vol_reclaim),
            "note": "unused volumes",
        },
        {
            "type": "Build Cache",
            "total": len(build_cache),
            "active": sum(1 for b in build_cache if b.get("InUse")),
            "size": cache_size,
            "size_human": _fmt_bytes(cache_size),
            "reclaimable": cache_reclaim,
            "reclaimable_human": _fmt_bytes(cache_reclaim),
            "note": "safe to prune when idle",
        },
    ]

    reclaim_total = img_reclaim + ctr_reclaim + vol_reclaim + cache_reclaim
    size_total = img_size + ctr_size + vol_size + cache_size

    return {
        "layers": layers,
        "total_size": size_total,
        "total_size_human": _fmt_bytes(size_total),
        "total_reclaimable": reclaim_total,
        "total_reclaimable_human": _fmt_bytes(reclaim_total),
    }


def list_containers(all_containers: bool = True) -> list[dict[str, Any]]:
    client = get_client()
    result = []
    for c in client.containers.list(all=all_containers):
        attrs = c.attrs
        state = attrs.get("State") or {}
        ports = attrs.get("NetworkSettings", {}).get("Ports") or {}
        published = []
        for container_port, bindings in ports.items():
            if not bindings:
                published.append(container_port)
                continue
            for b in bindings:
                host = b.get("HostIp") or "0.0.0.0"
                published.append(f"{host}:{b.get('HostPort')}→{container_port}")

        size_rw = attrs.get("SizeRw")
        size_root = attrs.get("SizeRootFs")
        created_raw = attrs.get("Created")
        if isinstance(created_raw, str):
            created_ts = datetime.fromisoformat(created_raw.replace("Z", "+00:00")).timestamp()
        else:
            created_ts = created_raw

        result.append(
            {
                "id": c.short_id,
                "full_id": c.id,
                "name": c.name,
                "image": attrs.get("Config", {}).get("Image")
                or (c.image.tags[0] if c.image.tags else c.image.short_id),
                "status": c.status,
                "state": state.get("Status") or c.status,
                "health": (state.get("Health") or {}).get("Status"),
                "created": _ago(created_ts),
                "ports": published,
                "size_rw_human": _fmt_bytes(size_rw) if size_rw is not None else None,
                "size_root_human": _fmt_bytes(size_root) if size_root is not None else None,
                "labels": attrs.get("Config", {}).get("Labels") or {},
            }
        )
    # Running first, then alphabetical
    order = {"running": 0, "restarting": 1, "paused": 2, "exited": 3, "created": 4, "dead": 5}
    result.sort(key=lambda x: (order.get(x["state"], 9), x["name"]))
    return result


def list_images() -> list[dict[str, Any]]:
    client = get_client()
    usage_counts: dict[str, int] = {}
    for c in client.containers.list(all=True):
        try:
            img_id = c.image.id
        except Exception:
            continue
        usage_counts[img_id] = usage_counts.get(img_id, 0) + 1

    result = []
    for img in client.images.list(all=False):
        tags = img.tags or ["<none>:<none>"]
        created_raw = img.attrs.get("Created")
        if isinstance(created_raw, str):
            created_ts = datetime.fromisoformat(created_raw.replace("Z", "+00:00")).timestamp()
        else:
            created_ts = created_raw

        result.append(
            {
                "id": img.short_id.replace("sha256:", ""),
                "full_id": img.id,
                "tags": tags,
                "primary_tag": tags[0],
                "size": img.attrs.get("Size") or 0,
                "size_human": _fmt_bytes(img.attrs.get("Size") or 0),
                "created": _ago(created_ts),
                "containers": usage_counts.get(img.id, 0),
                "dangling": "<none>" in tags[0],
            }
        )
    result.sort(key=lambda x: (-x["size"], x["primary_tag"]))
    return result


def list_volumes() -> list[dict[str, Any]]:
    client = get_client()
    # Map volume name -> container names
    usage: dict[str, list[str]] = {}
    for c in client.containers.list(all=True):
        for m in c.attrs.get("Mounts") or []:
            if m.get("Type") == "volume" and m.get("Name"):
                usage.setdefault(m["Name"], []).append(c.name)

    result = []
    for vol in client.volumes.list():
        attrs = vol.attrs
        name = attrs.get("Name") or vol.name
        used_by = usage.get(name, [])
        # Size requires df; merge from client.df when available
        result.append(
            {
                "name": name,
                "driver": attrs.get("Driver"),
                "mountpoint": attrs.get("Mountpoint"),
                "created": _ago(
                    datetime.fromisoformat(attrs["CreatedAt"].replace("Z", "+00:00")).timestamp()
                    if attrs.get("CreatedAt")
                    else None
                ),
                "used_by": used_by,
                "in_use": len(used_by) > 0,
                "size": None,
                "size_human": "—",
            }
        )

    # Enrich sizes from df
    try:
        df = client.df()
        sizes = {
            v.get("Name"): (v.get("UsageData") or {}).get("Size")
            for v in (df.get("Volumes") or [])
        }
        for item in result:
            sz = sizes.get(item["name"])
            if sz is not None:
                item["size"] = sz
                item["size_human"] = _fmt_bytes(sz)
    except APIError:
        pass

    result.sort(key=lambda x: (x["in_use"], -(x["size"] or 0), x["name"]))
    return result


def container_action(container_id: str, action: str) -> dict[str, Any]:
    client = get_client()
    try:
        c = client.containers.get(container_id)
    except NotFound:
        return {"ok": False, "error": "Container not found"}

    try:
        if action == "start":
            c.start()
        elif action == "stop":
            c.stop(timeout=10)
        elif action == "restart":
            c.restart(timeout=10)
        elif action == "remove":
            c.remove(force=True, v=False)
        else:
            return {"ok": False, "error": f"Unknown action: {action}"}
        return {"ok": True, "action": action, "id": container_id, "name": c.name}
    except (APIError, DockerException) as exc:
        return {"ok": False, "error": str(exc)}


def remove_image(image_id: str, force: bool = False) -> dict[str, Any]:
    client = get_client()
    try:
        client.images.remove(image=image_id, force=force)
        return {"ok": True, "id": image_id}
    except (APIError, DockerException) as exc:
        return {"ok": False, "error": str(exc)}


def remove_volume(name: str, force: bool = False) -> dict[str, Any]:
    client = get_client()
    try:
        vol = client.volumes.get(name)
        vol.remove(force=force)
        return {"ok": True, "name": name}
    except (APIError, DockerException) as exc:
        return {"ok": False, "error": str(exc)}


def prune(target: str) -> dict[str, Any]:
    """target: containers | images | volumes | build_cache | system"""
    client = get_client()
    try:
        if target == "containers":
            data = client.containers.prune()
            space = data.get("SpaceReclaimed") or 0
            return {
                "ok": True,
                "target": target,
                "deleted": data.get("ContainersDeleted") or [],
                "space_reclaimed": space,
                "space_reclaimed_human": _fmt_bytes(space),
            }
        if target == "images":
            data = client.images.prune(filters={"dangling": False})
            space = data.get("SpaceReclaimed") or 0
            return {
                "ok": True,
                "target": target,
                "deleted": data.get("ImagesDeleted") or [],
                "space_reclaimed": space,
                "space_reclaimed_human": _fmt_bytes(space),
            }
        if target == "volumes":
            data = client.volumes.prune()
            space = data.get("SpaceReclaimed") or 0
            return {
                "ok": True,
                "target": target,
                "deleted": data.get("VolumesDeleted") or [],
                "space_reclaimed": space,
                "space_reclaimed_human": _fmt_bytes(space),
            }
        if target == "build_cache":
            data = client.api.prune_builds()
            space = data.get("SpaceReclaimed") or 0
            return {
                "ok": True,
                "target": target,
                "space_reclaimed": space,
                "space_reclaimed_human": _fmt_bytes(space),
            }
        if target == "system":
            # Stopped containers + unused networks + dangling images + build cache
            c = client.containers.prune()
            i = client.images.prune(filters={"dangling": True})
            n = client.networks.prune()
            b = client.api.prune_builds()
            space = (
                (c.get("SpaceReclaimed") or 0)
                + (i.get("SpaceReclaimed") or 0)
                + (b.get("SpaceReclaimed") or 0)
            )
            return {
                "ok": True,
                "target": target,
                "note": "Stopped containers, dangling images, unused networks, build cache. Volumes left alone.",
                "space_reclaimed": space,
                "space_reclaimed_human": _fmt_bytes(space),
                "details": {
                    "containers": c.get("ContainersDeleted") or [],
                    "images": i.get("ImagesDeleted") or [],
                    "networks": n.get("NetworksDeleted") or [],
                },
            }
        return {"ok": False, "error": f"Unknown prune target: {target}"}
    except (APIError, DockerException) as exc:
        return {"ok": False, "error": str(exc)}
