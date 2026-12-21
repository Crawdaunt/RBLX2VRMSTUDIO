"""FastAPI web platform server for RBLX2VRM Studio + OBS VTuber Plugin Hub."""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
import io
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Set
import uuid
import zipfile

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.obs_controller import (
    EXPRESSION_PRESETS,
    OBSController,
    ServerMicLipSync,
    detect_obs_active_mic_name,
)
from app.pipeline import (
    PROJECT_DIR,
    ConversionOptions,
    convert_raw_dir_to_vrm,
    convert_roblox_username_to_vrm,
    find_blender_executable,
)
from app.roblox_client import lookup_user
from app.vmc_osc import VMCUDPRelay


def _load_dotenv_if_present(dotenv_path: Path) -> None:
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dotenv_if_present(PROJECT_DIR / ".env")

JOBS_DIR = PROJECT_DIR / "jobs"
SAMPLES_DIR = PROJECT_DIR / "samples"
STATIC_DIR = PROJECT_DIR / "static"
OBS_PLUGIN_DIR = PROJECT_DIR / "obs_plugin"

JOBS_DIR.mkdir(parents=True, exist_ok=True)
OBS_PLUGIN_DIR.mkdir(parents=True, exist_ok=True)

PUBLIC_WEB_MODE = os.environ.get("PUBLIC_WEB_MODE", "false").strip().lower() in ("1", "true", "yes", "on")
OBS_CONTROL_TOKEN = os.environ.get("OBS_CONTROL_TOKEN", "").strip()
MAX_CONCURRENT_JOBS = max(1, int(os.environ.get("MAX_CONCURRENT_JOBS", "2")))
MAX_UPLOAD_MB = max(5, int(os.environ.get("MAX_UPLOAD_MB", "64")))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MAX_ZIP_FILES = 64
JOB_TTL_HOURS = max(1.0, float(os.environ.get("JOB_TTL_HOURS", "6")))
RATE_LIMIT_LOOKUP_PER_MIN = max(5, int(os.environ.get("RATE_LIMIT_LOOKUP_PER_MIN", "30")))
RATE_LIMIT_CONVERT_PER_MIN = max(2, int(os.environ.get("RATE_LIMIT_CONVERT_PER_MIN", "10")))
ALLOWED_UPLOAD_EXTS: Set[str] = {".obj", ".mtl", ".png", ".jpg", ".jpeg", ".zip", ".glb", ".gltf", ".fbx"}
JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")
JOB_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)

_rate_lock = threading.Lock()
_rate_buckets: Dict[str, Deque[float]] = defaultdict(deque)


def enforce_rate_limit(client_ip: str, bucket: str, max_per_min: int) -> None:
    now = time.monotonic()
    key = f"{bucket}:{client_ip}"
    with _rate_lock:
        q = _rate_buckets[key]
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= max_per_min:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({max_per_min} requests/min). Please wait before retrying.",
            )
        q.append(now)

obs_hub = OBSController(PROJECT_DIR / "obs_config.json")


def get_server_roblox_api_key() -> str:
    return (
        os.environ.get("ROBLOX_OPEN_CLOUD_API_KEY", "").strip()
        or os.environ.get("ROBLOX_API_KEY", "").strip()
    )


def cleanup_expired_jobs() -> None:
    cutoff = time.time() - JOB_TTL_HOURS * 3600.0
    try:
        for job_dir in JOBS_DIR.iterdir():
            if job_dir.is_dir() and job_dir.stat().st_mtime < cutoff:
                shutil.rmtree(job_dir, ignore_errors=True)
                JOB_RESULTS.pop(job_dir.name, None)
    except Exception:
        pass


def _is_loopback_ip(host: Optional[str]) -> bool:
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def _require_obs_host_access(request: Request) -> None:
    """Restrict host-machine OBS mic/hotkey controls strictly to localhost (or OBS_CONTROL_TOKEN)."""
    if PUBLIC_WEB_MODE and not OBS_CONTROL_TOKEN:
        raise HTTPException(
            status_code=403,
            detail="Host OBS hardware control is disabled in PUBLIC_WEB_MODE. Download the .ZIP Starter Pack to run the OBS plugin locally on your own PC.",
        )
    client_host = request.client.host if request.client else ""
    # Also ensure X-Forwarded-For isn't spoofing loopback through a public reverse proxy
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if not forwarded and _is_loopback_ip(client_host):
        return
    token = request.headers.get("x-obs-token", "") or request.query_params.get("token", "")
    if OBS_CONTROL_TOKEN and token == OBS_CONTROL_TOKEN:
        return
    raise HTTPException(
        status_code=403,
        detail="OBS host controls are restricted to localhost (127.0.0.1).",
    )


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    cleanup_expired_jobs()
    if not PUBLIC_WEB_MODE:
        obs_hub.startup(asyncio.get_running_loop())
    try:
        yield
    finally:
        if not PUBLIC_WEB_MODE:
            obs_hub.shutdown()


app = FastAPI(
    title="RBLX2VRM Studio — Roblox to VTuber Web Platform",
    version="2.4.5",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_and_cache_headers(request: Request, call_next):
    # Tolerate accidental '/obs' or '/dock' suffix in OBS Script server_url (e.g. /obs/api/obs/trigger -> /api/obs/trigger)
    raw_path = request.scope.get("path", "")
    if raw_path.startswith("/obs/api/"):
        request.scope["path"] = raw_path[4:]
    elif raw_path.startswith("/dock/api/"):
        request.scope["path"] = raw_path[5:]
    elif raw_path in ("/obs/obs", "/dock/obs"):
        request.scope["path"] = "/obs"

    response = await call_next(request)
    p = request.scope.get("path", request.url.path)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if p in ("/", "/dock"):
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
    if p in ("/", "/obs", "/dock") or p.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# In-memory job registry (maps job_id -> path to generated .vrm)
JOB_RESULTS: Dict[str, Path] = {}


class LookupRequest(BaseModel):
    username: str


class RobloxConvertRequest(BaseModel):
    username: str
    api_key: Optional[str] = ""
    target_height: float = 1.50
    shader_mode: str = "mtoon"
    mouth_style: str = "cat"
    enable_face_rig: bool = True
    enable_spring_bones: bool = True
    tos_accepted: bool = True
    title: Optional[str] = None
    author: Optional[str] = None


class OBSTriggerRequest(BaseModel):
    expression: Optional[str] = None
    pose: Optional[str] = None
    toggle: bool = True
    source: str = "api"


def build_starter_pack_zip(vrm_path: Path) -> bytes:
    """Create an in-memory VTuber Starter Pack .zip containing the .vrm, OBS Lua plugin, and quickstart guide."""
    avatar_name = vrm_path.stem
    guide = f"""# {avatar_name} — VTuber Starter Pack (RBLX2VRM Studio)

Included in this bundle:
1. `{vrm_path.name}` — Normalized UniVRM-0.115.0 (`.vrm` 0.0) 3D VTuber model
   - 19 Humanoid Bones (T-pose normalized, zero non-identity rest rotations)
   - 12 VRM Facial Expressions & Lip-Sync Visemes (`Blink`, `Blink_L`, `Blink_R`, `A`, `I`, `U`, `E`, `O`, `Joy`, `Fun`, `Angry`, `Sorrow`)
   - MToon anime shaders & secondary spring-bone physics
2. `OBS_Plugin/rblx2vrm_obs_plugin.lua` — Native OBS Studio Lua plugin with hotkeys & auto-overlay
3. `VMC_Bridge/vmc_udp_bridge.py` — Standalone WebSocket (`ws://127.0.0.1:39540`) -> UDP (`127.0.0.1:39539`) VMC OSC relay for remote browser tracking

---

## Option A: Use in 3D VTuber Tracking Software (Webcam / iPhone / Mic / VMC)
- **VNyan (Free, Recommended)**: `Avatar -> Load Avatar -> Select {vrm_path.name}` (Enable VMC Receiver on port `39539` under Settings -> VMC to receive RBLX2VRM webcam full-body mocap!)
- **VSeeFace (Free)**: `Add Avatar -> Select {vrm_path.name} -> Start` (`General Settings -> OSC/VMC receiver -> Enable`, Port `39539`)
- **Warudo (Free on Steam)**: Copy `{vrm_path.name}` into Warudo's `StreamingAssets/Characters` folder (Select `VMC Receiver` blueprint/motion source on port `39539`)
- **Animaze / Luppet / VMagicMirror**: Import `{vrm_path.name}` directly as a `.vrm` model
*(Note: VTube Studio 2D only accepts 2D Live2D `.vts`/`.moc3` rigs; for 3D `.vrm` models use VNyan, VSeeFace, Warudo, or the built-in OBS Browser Overlay.)*

## Option B: Direct OBS Studio Overlay + Expression Keybinds
1. Run RBLX2VRM Studio locally (`START_OBS_STUDIO.bat` or `uvicorn app.server:app --port 8765`).
2. In OBS Studio: `Tools -> Scripts -> +` -> pick `OBS_Plugin/rblx2vrm_obs_plugin.lua`.
3. Add Custom Dock: `Docks -> Custom Browser Docks` -> Name `RBLX2VRM`, URL `http://127.0.0.1:8765/dock`.
4. Switch expressions anytime while gaming with `Alt+1`..`Alt+0` (or customize any keybind in `/dock`).
"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(vrm_path, arcname=vrm_path.name)
        lua_file = OBS_PLUGIN_DIR / "rblx2vrm_obs_plugin.lua"
        if lua_file.is_file():
            zf.write(lua_file, arcname="OBS_Plugin/rblx2vrm_obs_plugin.lua")
        vmc_bridge_file = PROJECT_DIR / "scripts" / "vmc_udp_bridge.py"
        if vmc_bridge_file.is_file():
            zf.write(vmc_bridge_file, arcname="VMC_Bridge/vmc_udp_bridge.py")
        zf.writestr("QUICKSTART_AND_REQUIREMENTS.md", guide.encode("utf-8"))
        zf.writestr(
            "ATTRIBUTION_AND_TOS.txt",
            (
                "IP & TERMS OF USE NOTICE\n"
                "------------------------\n"
                "1. Avatar meshes, textures, and UGC accessories remain the intellectual property of\n"
                "   their respective creators and/or Roblox Corporation.\n"
                "2. This converted .vrm file is marked OnlyAuthor / Redistribution_Prohibited / Commercial Disallow\n"
                "   for personal VTubing and streaming use only. Do NOT resell or redistribute third-party UGC assets.\n"
                "3. RBLX2VRM Studio is an independent creator tool and is not affiliated with, endorsed,\n"
                "   or sponsored by Roblox Corporation.\n"
            ).encode("utf-8"),
        )
    return buf.getvalue()


@app.get("/", response_class=HTMLResponse)
def serve_index():
    index_path = STATIC_DIR / "index.html"
    return HTMLResponse(index_path.read_text(encoding="utf-8"))


@app.get("/obs", response_class=HTMLResponse)
def serve_obs_overlay():
    obs_path = STATIC_DIR / "obs.html"
    return HTMLResponse(obs_path.read_text(encoding="utf-8"))


@app.get("/dock", response_class=HTMLResponse)
def serve_obs_dock(request: Request):
    _require_obs_host_access(request)
    dock_path = STATIC_DIR / "dock.html"
    return HTMLResponse(dock_path.read_text(encoding="utf-8"))


@app.get("/api/health")
def health():
    try:
        blender_exe = find_blender_executable()
        blender_ok = True
    except FileNotFoundError as exc:
        blender_exe = f"MISSING: {exc}"
        blender_ok = False
    sample_vrm = SAMPLES_DIR / "Suspeeek" / "work" / "Suspeeek.vrm"
    return {
        "ok": True,
        "version": "2.4.5",
        "public_web_mode": PUBLIC_WEB_MODE,
        "blender_ok": blender_ok,
        "blender": "ready" if (PUBLIC_WEB_MODE and blender_ok) else blender_exe,
        "sample_available": sample_vrm.is_file(),
        "server_api_key_configured": bool(get_server_roblox_api_key()),
        "limits": {
            "max_concurrent_jobs": MAX_CONCURRENT_JOBS,
            "max_upload_mb": MAX_UPLOAD_MB,
            "job_ttl_hours": JOB_TTL_HOURS,
        },
    }


@app.get("/api/samples/Suspeeek_thumb.png")
def get_sample_thumb():
    thumb = SAMPLES_DIR / "Suspeeek" / "avatar_720.png"
    if not thumb.is_file():
        thumb = SAMPLES_DIR / "Suspeeek" / "work" / "front_neutral.png"
    if not thumb.is_file():
        raise HTTPException(status_code=404, detail="Sample thumbnail not found.")
    return FileResponse(path=str(thumb), media_type="image/png")


@app.get("/api/samples/Suspeeek.vrm")
def get_sample_vrm():
    sample_vrm = SAMPLES_DIR / "Suspeeek" / "work" / "Suspeeek.vrm"
    if not sample_vrm.is_file():
        raise HTTPException(status_code=404, detail="Sample Suspeeek.vrm not built yet.")
    return FileResponse(
        path=str(sample_vrm),
        media_type="model/gltf-binary",
        filename="Suspeeek.vrm",
    )


@app.get("/api/samples/Suspeeek-VTuber-Pack.zip")
def get_sample_pack():
    sample_vrm = SAMPLES_DIR / "Suspeeek" / "work" / "Suspeeek.vrm"
    if not sample_vrm.is_file():
        raise HTTPException(status_code=404, detail="Sample Suspeeek.vrm not built yet.")
    payload = build_starter_pack_zip(sample_vrm)
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="Suspeeek-VTuber-Pack.zip"'},
    )


# --- OBS Plugin REST & WebSocket Endpoints (Localhost-Protected) ---

@app.get("/api/obs/state")
def api_obs_get_state(request: Request):
    _require_obs_host_access(request)
    return {
        "state": obs_hub.get_state(),
        "presets": list(EXPRESSION_PRESETS.keys()),
        "lua_plugin_path": str(OBS_PLUGIN_DIR / "rblx2vrm_obs_plugin.lua"),
    }


@app.post("/api/obs/state")
def api_obs_update_state(request: Request, patch: Dict[str, Any] = Body(...)):
    _require_obs_host_access(request)
    updated = obs_hub.update_state(patch)
    return {"ok": True, "state": updated}


@app.get("/api/obs/trigger")
def api_obs_trigger_get(
    request: Request,
    expression: Optional[str] = Query(default=None),
    pose: Optional[str] = Query(default=None),
    toggle: bool = Query(default=True),
    source: str = Query(default="http"),
):
    _require_obs_host_access(request)
    snap = obs_hub.trigger(expression=expression, pose=pose, toggle=toggle, source=source)
    return {"ok": True, "expression": snap["expression"], "pose": snap["pose"], "state": snap}


@app.post("/api/obs/trigger")
def api_obs_trigger_post(request: Request, req: OBSTriggerRequest):
    _require_obs_host_access(request)
    snap = obs_hub.trigger(expression=req.expression, pose=req.pose, toggle=req.toggle, source=req.source)
    return {"ok": True, "expression": snap["expression"], "pose": snap["pose"], "state": snap}


@app.get("/api/obs/pause_hotkeys")
def api_obs_pause_hotkeys(
    request: Request,
    seconds: float = Query(default=30.0),
):
    """Temporarily pause Win32 RegisterHotKey so OBS Settings -> Hotkeys or /dock can capture Alt+1..0 combos."""
    _require_obs_host_access(request)
    pause = seconds > 0
    updated = obs_hub.update_state({"hotkey_recording": pause, "recording_timeout_sec": seconds})
    return {"ok": True, "hotkey_recording": updated.get("hotkey_recording", False)}


@app.get("/api/obs/reload")
@app.post("/api/obs/reload")
def api_obs_reload_overlay(
    request: Request,
    target: str = Query(default="all"),
):
    """Broadcast a live reload signal to connected OBS /obs overlay and/or /dock clients."""
    _require_obs_host_access(request)
    clean_target = target.strip().lower()
    if clean_target not in ("all", "obs", "dock"):
        clean_target = "all"
    obs_hub.broadcast_sync({"type": "reload", "target": clean_target, "ts": time.time()})
    return {"ok": True, "target": clean_target, "clients": len(obs_hub._clients)}


@app.get("/api/obs/mics")
def api_obs_list_mics(
    request: Request,
    refresh: bool = Query(default=False),
):
    _require_obs_host_access(request)
    if refresh or not obs_hub.mic.is_stream_healthy():
        obs_hub.mic.refresh_audio_backend()
        obs_hub._sync_mic_runtime_fields()
        obs_hub.broadcast_sync({"type": "state", "state": obs_hub.get_state()})
    avail = ServerMicLipSync.available_input_devices() if hasattr(ServerMicLipSync, "available_input_devices") else ServerMicLipSync.available_input_names()
    return {
        "devices": ServerMicLipSync.list_input_devices(),
        "obs_detected_mic": detect_obs_active_mic_name(avail),
        "state": obs_hub.get_state(),
    }


@app.get("/api/obs/sync_mic")
def api_obs_sync_mic(
    request: Request,
    mic_name: Optional[str] = Query(default=None),
    muted: Optional[bool] = Query(default=None),
    volume: Optional[float] = Query(default=None),
):
    _require_obs_host_access(request)
    snap = obs_hub.sync_from_obs_plugin(mic_name=mic_name, muted=muted, volume=volume)
    return {"ok": True, "mic": snap["mic"]}


@app.get("/api/obs/models")
def api_obs_list_models(request: Request):
    _require_obs_host_access(request)
    models: List[Dict[str, str]] = []
    sample_vrm = SAMPLES_DIR / "Suspeeek" / "work" / "Suspeeek.vrm"
    if sample_vrm.is_file():
        models.append({"name": "Suspeeek.vrm (Sample)", "url": "/api/samples/Suspeeek.vrm", "filename": "Suspeeek.vrm"})
    for job_dir in sorted(JOBS_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True):
        for vf in (job_dir / "work").glob("*.vrm"):
            models.append({
                "name": f"{vf.name} ({job_dir.name})",
                "url": f"/api/jobs/{job_dir.name}/{vf.name}",
                "filename": vf.name,
            })
    return {"models": models}


@app.get("/api/obs/plugin.lua")
def api_obs_download_lua():
    lua_path = OBS_PLUGIN_DIR / "rblx2vrm_obs_plugin.lua"
    if not lua_path.is_file():
        raise HTTPException(status_code=404, detail="OBS Lua plugin script not found.")
    return FileResponse(
        path=str(lua_path),
        media_type="text/x-lua",
        filename="rblx2vrm_obs_plugin.lua",
    )


@app.get("/api/vmc/bridge.py")
def api_vmc_download_bridge():
    bridge_path = PROJECT_DIR / "scripts" / "vmc_udp_bridge.py"
    if not bridge_path.is_file():
        raise HTTPException(status_code=404, detail="VMC UDP bridge script not found.")
    return FileResponse(
        path=str(bridge_path),
        media_type="text/x-python",
        filename="vmc_udp_bridge.py",
    )


@app.websocket("/ws/vmc")
async def ws_vmc_endpoint(ws: WebSocket):
    """Receive binary VMC OSC bundles from local Studio UI and transmit them over UDP (default 127.0.0.1:39539)."""
    client_host = ws.client.host if ws.client else ""
    forwarded = ws.headers.get("x-forwarded-for", "").strip()
    token = ws.query_params.get("token", "")
    allowed_local = (not PUBLIC_WEB_MODE) and (not forwarded) and _is_loopback_ip(client_host)
    allowed_token = bool(OBS_CONTROL_TOKEN and token == OBS_CONTROL_TOKEN)
    if not (allowed_local or allowed_token):
        await ws.close(code=1008)
        return

    await ws.accept()
    relay = VMCUDPRelay("127.0.0.1", 39539)
    try:
        await ws.send_json({"type": "vmc_stats", "ok": True, **relay.get_stats()})
        while True:
            packet = await ws.receive()
            if packet.get("type") == "websocket.disconnect":
                break
            raw_bytes = packet.get("bytes")
            raw_text = packet.get("text")
            if raw_bytes:
                relay.send_osc_packet(raw_bytes)
                if relay.packets_sent % 60 == 0:
                    await ws.send_json({"type": "vmc_stats", "ok": True, **relay.get_stats()})
            elif raw_text:
                try:
                    cfg = json.loads(raw_text)
                    if cfg.get("type") == "vmc_target":
                        relay.set_target(
                            str(cfg.get("host", "127.0.0.1")),
                            int(cfg.get("port", 39539)),
                        )
                        await ws.send_json({"type": "vmc_stats", "ok": True, **relay.get_stats()})
                except ValueError as err:
                    await ws.send_json({"type": "vmc_error", "error": str(err)})
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        relay.close()


@app.websocket("/ws/obs")
async def ws_obs_endpoint(ws: WebSocket):
    client_host = ws.client.host if ws.client else ""
    forwarded = ws.headers.get("x-forwarded-for", "").strip()
    token = ws.query_params.get("token", "")
    allowed_local = (not PUBLIC_WEB_MODE) and (not forwarded) and _is_loopback_ip(client_host)
    allowed_token = bool(OBS_CONTROL_TOKEN and token == OBS_CONTROL_TOKEN)
    if not (allowed_local or allowed_token):
        await ws.close(code=1008)
        return
    await ws.accept()
    await obs_hub.register_ws(ws)
    try:
        while True:
            msg = await ws.receive_json()
            mtype = msg.get("type")
            if mtype == "trigger":
                obs_hub.trigger(
                    expression=msg.get("expression"),
                    pose=msg.get("pose"),
                    toggle=bool(msg.get("toggle", True)),
                    source=str(msg.get("source", "ws")),
                )
            elif mtype == "patch" and isinstance(msg.get("patch"), dict):
                obs_hub.update_state(msg["patch"])
            elif mtype == "mocap":
                await obs_hub.broadcast_async(msg)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        obs_hub.unregister_ws(ws)


# --- Roblox Lookup & Conversion Endpoints ---

@app.post("/api/roblox/lookup")
def api_lookup_user(req: LookupRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    enforce_rate_limit(client_ip, "lookup", RATE_LIMIT_LOOKUP_PER_MIN)
    try:
        return lookup_user(req.username)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/convert/roblox")
def api_convert_roblox(req: RobloxConvertRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    enforce_rate_limit(client_ip, "convert", RATE_LIMIT_CONVERT_PER_MIN)
    if not req.tos_accepted:
        raise HTTPException(
            status_code=400,
            detail="You must confirm avatar ownership/permission and agree to the Terms of Use before converting.",
        )
    cleanup_expired_jobs()
    effective_key = (req.api_key or "").strip() or get_server_roblox_api_key()
    if not effective_key:
        raise HTTPException(
            status_code=400,
            detail="No Roblox Open Cloud API key provided. Paste a free personal Open Cloud key, or use the 'Upload 3D Export' tab (no API key needed).",
        )

    if not JOB_SEMAPHORE.acquire(timeout=45):
        raise HTTPException(status_code=503, detail="Rigging workers are busy. Please retry in a few seconds.")

    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    opts = ConversionOptions(
        target_height=max(0.8, min(2.4, req.target_height)),
        shader_mode=req.shader_mode,
        mouth_style=req.mouth_style,
        enable_face_rig=req.enable_face_rig,
        enable_spring_bones=req.enable_spring_bones,
        title=req.title or req.username.strip() or "Roblox VTuber",
        author=req.author or req.username.strip() or "RBLX2VRM Studio",
    )
    try:
        res = convert_roblox_username_to_vrm(
            username_or_id=req.username,
            api_key=effective_key,
            job_dir=job_dir,
            opts=opts,
        )
        vrm_path = Path(res["vrm_path"])
        JOB_RESULTS[job_id] = vrm_path
        vrm_url = f"/api/jobs/{job_id}/{res['vrm_filename']}"
        pack_url = f"/api/jobs/{job_id}/pack.zip"
        if not PUBLIC_WEB_MODE and not request.headers.get("x-forwarded-for") and _is_loopback_ip(client_ip):
            obs_hub.update_state({"vrm_url": vrm_url, "vrm_name": res["vrm_filename"]})
        return {
            "job_id": job_id,
            "vrm_url": vrm_url,
            "pack_url": pack_url,
            "filename": res["vrm_filename"],
            **res,
        }
    except PermissionError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=401, detail=str(exc))
    except ValueError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        JOB_SEMAPHORE.release()


@app.post("/api/convert/upload")
async def api_convert_upload(
    request: Request,
    files: List[UploadFile] = File(...),
    target_height: float = Form(1.50),
    shader_mode: str = Form("mtoon"),
    mouth_style: str = Form("cat"),
    enable_face_rig: bool = Form(True),
    enable_spring_bones: bool = Form(True),
    tos_accepted: bool = Form(True),
    title: str = Form("Custom Roblox Avatar"),
    author: str = Form("RBLX2VRM Studio"),
):
    client_ip = request.client.host if request.client else "unknown"
    enforce_rate_limit(client_ip, "convert", RATE_LIMIT_CONVERT_PER_MIN)
    if not tos_accepted:
        raise HTTPException(
            status_code=400,
            detail="You must confirm avatar ownership/permission and agree to the Terms of Use before converting.",
        )
    cleanup_expired_jobs()
    if not JOB_SEMAPHORE.acquire(timeout=45):
        raise HTTPException(status_code=503, detail="Rigging workers are busy. Please retry in a few seconds.")

    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    raw_dir = job_dir / "raw_upload"
    work_dir = job_dir / "work"
    raw_dir.mkdir(parents=True, exist_ok=True)

    try:
        total_bytes = 0
        extracted_count = 0
        for uf in files:
            fname = Path(uf.filename or "upload.bin").name
            ext = Path(fname).suffix.lower()
            if ext not in ALLOWED_UPLOAD_EXTS:
                raise HTTPException(status_code=400, detail=f"Unsupported file extension '{ext}'.")
            content = await uf.read()
            total_bytes += len(content)
            if total_bytes > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"Upload exceeds {MAX_UPLOAD_MB} MB maximum size limit.",
                )
            dest = raw_dir / fname
            dest.write_bytes(content)

            if ext == ".zip":
                uncompressed_sum = 0
                with zipfile.ZipFile(dest, "r") as zf:
                    for member in zf.infolist():
                        if member.is_dir():
                            continue
                        extracted_count += 1
                        if extracted_count > MAX_ZIP_FILES:
                            raise HTTPException(status_code=400, detail=f"Archive exceeds {MAX_ZIP_FILES} files limit.")
                        uncompressed_sum += member.file_size
                        if uncompressed_sum > MAX_UPLOAD_BYTES:
                            raise HTTPException(status_code=413, detail="Extracted archive exceeds size limit.")
                        safe_m = Path(member.filename).name
                        m_ext = Path(safe_m).suffix.lower()
                        if safe_m and m_ext in ALLOWED_UPLOAD_EXTS and m_ext != ".zip":
                            (raw_dir / safe_m).write_bytes(zf.read(member.filename))

        opts = ConversionOptions(
            target_height=max(0.8, min(2.4, target_height)),
            shader_mode=shader_mode,
            mouth_style=mouth_style,
            enable_face_rig=enable_face_rig,
            enable_spring_bones=enable_spring_bones,
            title=title,
            author=author,
        )
        res = convert_raw_dir_to_vrm(raw_dir, work_dir, f"{title}.vrm", opts)
        vrm_path = Path(res["vrm_path"])
        JOB_RESULTS[job_id] = vrm_path
        vrm_url = f"/api/jobs/{job_id}/{res['vrm_filename']}"
        pack_url = f"/api/jobs/{job_id}/pack.zip"
        if not PUBLIC_WEB_MODE and not request.headers.get("x-forwarded-for") and _is_loopback_ip(client_ip):
            obs_hub.update_state({"vrm_url": vrm_url, "vrm_name": res["vrm_filename"]})
        return {
            "job_id": job_id,
            "vrm_url": vrm_url,
            "pack_url": pack_url,
            "filename": res["vrm_filename"],
            **res,
        }
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        JOB_SEMAPHORE.release()


def _resolve_job_vrm(job_id: str) -> Path:
    if not JOB_ID_RE.match(job_id or ""):
        raise HTTPException(status_code=400, detail="Invalid job ID.")
    vrm_path = JOB_RESULTS.get(job_id)
    if vrm_path is None or not vrm_path.is_file():
        matches = list((JOBS_DIR / job_id / "work").glob("*.vrm"))
        if not matches:
            raise HTTPException(status_code=404, detail="VRM file not found or expired.")
        vrm_path = matches[0]
    return vrm_path


@app.get("/api/jobs/{job_id}/pack.zip")
def download_job_pack(job_id: str):
    vrm_path = _resolve_job_vrm(job_id)
    payload = build_starter_pack_zip(vrm_path)
    zip_name = f"{vrm_path.stem}-VTuber-Pack.zip"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_name}"'},
    )


@app.get("/api/jobs/{job_id}/{filename}")
def download_job_vrm(job_id: str, filename: str):
    vrm_path = _resolve_job_vrm(job_id)
    return FileResponse(
        path=str(vrm_path),
        media_type="model/gltf-binary",
        filename=vrm_path.name,
    )
