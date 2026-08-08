"""Docker Monitor — local web dashboard API."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from app import disk_watch
from app import docker_service as ds
from app import mac_disk as md
from app import mac_pressure as mp
from app import ntfy_alerts

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    disk_watch.start_watcher()
    yield
    disk_watch.stop_watcher()


app = FastAPI(title="Docker Monitor", version="0.1.0", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=STATIC), name="assets")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
def api_status() -> dict:
    return ds.connection_ok()


@app.get("/api/disk")
def api_disk() -> dict:
    try:
        return ds.disk_usage()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/mac/volume")
async def api_mac_volume() -> dict:
    """Instant Mac free/used — no directory scan. Also records a history sample."""
    try:
        pressure = await run_in_threadpool(mp.pressure_report, True)
        return {"volume": pressure["volume"], "pressure": pressure}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/mac/pressure")
async def api_mac_pressure(record: bool = Query(True)) -> dict:
    try:
        return await run_in_threadpool(mp.pressure_report, record)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/mac/history")
async def api_mac_history(limit: int = Query(288, ge=10, le=2000)) -> dict:
    try:
        history = await run_in_threadpool(mp.read_history, limit)
        return {"history": history, "drop_events": mp.drop_events(history)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/mac/thin-snapshots")
async def api_mac_thin_snapshots() -> dict:
    try:
        return await run_in_threadpool(mp.thin_local_snapshots)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/mac/watcher")
def api_mac_watcher() -> dict:
    return disk_watch.watcher_status()


@app.post("/api/mac/notify-test")
async def api_mac_notify_test() -> dict:
    """Send a test notification to ntfy (for verifying the Notify app)."""
    result = await run_in_threadpool(
        ntfy_alerts.send_ntfy,
        "Disk & Docker Monitor is connected. You'll get alerts when free space is low (<40 GB / <15%) or vanishing fast (≥10 GB in ~15 min).",
        title="Mac Disk Monitor connected",
        priority="default",
        tags="white_check_mark,floppy_disk",
    )
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=result.get("error", "ntfy failed"))
    return result


@app.get("/api/mac/disk")
async def api_mac_disk(force: bool = Query(False)) -> dict:
    try:
        return await run_in_threadpool(md.overview, force)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/mac/scan")
async def api_mac_scan(path: str = Query(...), force: bool = Query(False)) -> dict:
    try:
        return await run_in_threadpool(md.scan_path, path, force)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NotADirectoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/containers")
def api_containers(all: bool = Query(True)) -> list:
    try:
        return ds.list_containers(all_containers=all)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/containers/{container_id}/{action}")
def api_container_action(container_id: str, action: str) -> dict:
    if action not in {"start", "stop", "restart", "remove"}:
        raise HTTPException(status_code=400, detail="Invalid action")
    result = ds.container_action(container_id, action)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "Action failed"))
    return result


@app.get("/api/images")
def api_images() -> list:
    try:
        return ds.list_images()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.delete("/api/images/{image_id:path}")
def api_delete_image(image_id: str, force: bool = False) -> dict:
    result = ds.remove_image(image_id, force=force)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "Remove failed"))
    return result


@app.get("/api/volumes")
def api_volumes() -> list:
    try:
        return ds.list_volumes()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.delete("/api/volumes/{name}")
def api_delete_volume(name: str, force: bool = False) -> dict:
    result = ds.remove_volume(name, force=force)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "Remove failed"))
    return result


@app.post("/api/prune/{target}")
def api_prune(target: str) -> dict:
    if target not in {"containers", "images", "volumes", "build_cache", "system"}:
        raise HTTPException(status_code=400, detail="Invalid prune target")
    result = ds.prune(target)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "Prune failed"))
    return result
