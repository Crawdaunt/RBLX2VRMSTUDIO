# RBLX2VRM Studio v2.4.5 — Launch-Ready Roblox Avatar to 3D VTuber (`.VRM`) Web Platform

Turn **anyone's Roblox avatar** (`R15` or `R6`, `3D Dynamic Heads` or `Classic 2D Faces`) into a broadcast-ready, UniVRM-normalized **3D VTuber model (`.vrm` 0.0)** — complete with **built-in single-webcam Full-Body & Mitt-Hand Motion Tracking**, **Virtual Motion Capture (VMC) OSC UDP streaming** (`VSeeFace` / `Warudo` / `VNyan`), **interactive Bongo Cat-style OBS Desk poses with live Windows mouse/keyboard tracking**, live WebGL preview, 12 facial expressions & `:3` / vowel lip-sync blendshapes, secondary spring-bone cape physics, a downloadable `.ZIP` VTuber Starter Pack, and a native **OBS Studio VTuber Plugin & Global Keybind Deck**.

## What's New in v2.4.5
- **20-Bone Smooth VRM Rig (`upperChest` + Cross-Joint Feathering):** Added `upperChest` to the normalized spine chain (`hips → spine → chest → upperChest → neck → head`) with smooth `_smoothstep` weight feathering across shoulders, elbows, wrists, hips, knees, and ankles.
- **Upgraded Webcam Full-Body Tracker:** Upgraded to `pose_landmarker_full`, frame-synced `requestVideoFrameCallback`, 478-point `FaceLandmarker` head matrix (`facialTransformationMatrixes`), gimbal-free elbow pole-vector kinematics, seated desk torso stabilization, anti-dropout wrist hold/decay, and world-space camera-tilt calibration.
- **Bongo Cat OBS Desk Poses (Mouse + Key Tracking):** Added **`Bongo Gamer`**, **`Bongo Peek :3`**, and **`Bongo Dual-Tap`** with global Win32 mouse/click/key polling (`GetCursorPos` + `GetAsyncKeyState`), sculpted 3D gaming mouse, character-facing beveled mechanical keyboard with cyan press glow, and resting left arm/hand placement that keeps pressed keys 100% visible.
- **OBS Plugin Reliability & Live Updater:** Fixed double-trigger keybind cancellation (`280 ms` per-action debounce + automatic hotkey capture pause while rebinding), added OBS loopback mic filtering with PortAudio dead-mic auto-recovery + **Refresh Mics** button, and added **`UPDATE_OBS_OVERLAY.bat`** + `/api/obs/reload` for zero-downtime live overlay reloads.

---

## 1. Core Platform Capabilities

- **Convert Any Roblox Avatar (3 Input Modes)**
  1. **Public 1-Click Mode (`ROBLOX_OPEN_CLOUD_API_KEY` set on server)**: Visitors enter *only* a Roblox Username or User ID and click **Convert Avatar to VTuber (`.VRM`)**.
  2. **Bring-Your-Own Free Open Cloud Key**: Visitors paste a transient Roblox Open Cloud key (never stored on disk).
  3. **Zero-Key 3D Export Upload**: Visitors drop a `.zip` / `.obj + .mtl + .png` / `.glb` / `.fbx` (up to `64 MB`) exported from Roblox Studio using the built-in 1-line Lua spawner.
- **Pre-Flight Avatar Compatibility Analyzer**: Inspects any Roblox user's equipped assets (`R15` vs `R6`, `3D Dynamic Head` vs `Classic Head`, `BackAccessory` spring physics, `ShoulderAccessory` anti-clipping clearance, and `3D Layered Clothing` advisories) before rigging.
- **UniVRM-0.115 Compliant `.VRM` 0.0 Output**:
  - 20 humanoid bones (including `upperChest`) normalized to exact T-pose with identity rest rotations (`rotation: null`, `scale: null`) and recomputed `inverseBindMatrices` so Unity **UniVRM** apps (**VNyan**, **VSeeFace**, **Warudo**, **Animaze**) load with zero bone-twist errors.
  - Automatic `rbx_alphamode overlay` face/skin compositing over `Kd` skin colors while preserving `BLEND` transparency on glasses/visors.
  - Non-layered single-surface 3D eye blink, brow, and `:3` / oval lip-sync deformers (`Blink`, `Blink_L`, `Blink_R`, `A`, `I`, `U`, `E`, `O`, `Joy`, `Fun`, `Angry`, `Sorrow`).
  - Automatic `cape_0..N` spring-bone physics chains for capes, wings, and back accessories.
- **Built-In Single-Webcam Full-Body Motion Capture & VMC OSC Performer (`static/tracking/`)**:
  - Real-time async `@mediapipe/tasks-vision` (`PoseLandmarker` + `HandLandmarker` + `FaceLandmarker`) driving all 19 VRM humanoid bones, 3-DOF blocky mitt-hand palm/wrist orientation (plus dynamic finger curl when finger bones exist), ARKit-to-VRM facial blink & vowel blendshapes, One-Euro Quaternion `slerp` smoothing, 3-second neutral pose calibration, and seated/desk leg-occlusion fallback.
  - **VMC Protocol Binary OSC Output (`UDP 39539`)**: Packs standard VMC OSC `#bundle` packets (`/VMC/Ext/OK`, `/VMC/Ext/T`, `/VMC/Ext/Root/Pos`, `/VMC/Ext/Bone/Pos`, `/VMC/Ext/Blend/Val`, `/VMC/Ext/Blend/Apply`) in Unity left-handed coordinates with `HumanBodyBones` PascalCase names at `30 Hz` or `60 Hz` for **VSeeFace**, **Warudo**, and **VNyan**.
- **Full VTuber + OBS Starter Pack (`.ZIP`)**: One-click bundle with `<Username>.vrm`, `OBS_Plugin/rblx2vrm_obs_plugin.lua`, and `QUICKSTART_AND_REQUIREMENTS.md`.
- **Production Safeguards**: Worker concurrency semaphore (`MAX_CONCURRENT_JOBS`), upload byte cap (`MAX_UPLOAD_MB`), and automatic TTL job cleanup (`JOB_TTL_HOURS`).

---

## 2. Complete Requirements & Compatibility Reference

### A. Roblox Avatar Requirements
| Component | Status | Notes & Recommendations |
| :--- | :--- | :--- |
| **R15 Avatars** | **Optimal** | Full 19-bone humanoid rig with centered shoulder-cap T-pose rotation. Recommended for full arm/elbow/leg tracking. |
| **R6 Blocky Avatars** | **Supported** | Auto-segmented into upper/lower limbs so waving & idle poses bend cleanly. |
| **3D Dynamic Heads** | **Optimal** | Native detached 3D eye/brow/mouth islands deform flush along a smooth skin-only `BVHTree`. |
| **Classic 2D Decal Faces** | **Supported** | Transparent face overlays composite onto your exact skin color + flush procedural `FaceInk` mouth loop for lip-sync. |
| **Capes / Wings / Back Items** | **Spring Physics** | Weighted to a multi-segment `secondaryAnimation` spring-bone chain. |
| **Shoulder Pets / Plushies** | **Protected** | Anchored upright to `leftShoulder` / `rightShoulder` with `+2.0 cm` anti-clip clearance. |
| **3D Layered Clothing** | **Static Bake** | Outer clothing cage is baked to static geometry and skinned to body bones; fitted jackets work best (avoid floor-length ballgowns). |

### B. Supported VTuber & Streaming Software
| Software | Format | Supported? | Notes |
| :--- | :--- | :--- | :--- |
| **Built-in OBS Studio Plugin** | `.vrm` via `/obs` | **Yes (60 FPS)** | Includes Webcam Full-Body Mocap relay, OBS Mic auto-follow lip-sync, `Alt+1..Alt+0` global hotkeys, and `/dock` keybind recorder. |
| **XR Animator** (Free, Open-Source) | `.vrm` 0.0 | **Yes (Full-Body)** | Dedicated single-webcam full-body + hand + leg mocap & VMC sender. |
| **VNyan** (Free) | `.vrm` 0.0 | **Yes (Verified)** | `Avatar -> Load Avatar` (webcam, iPhone ARKit, Leap Motion, mic lip-sync). |
| **VSeeFace** (Free) | `.vrm` 0.0 | **Yes (Verified)** | `Add Avatar` -> select `.vrm` -> select Camera & Mic -> `Start`. |
| **Warudo** (Free on Steam) | `.vrm` 0.0 | **Yes (Verified)** | Copy `.vrm` into `StreamingAssets/Characters`. |
| **Animaze / VMagicMirror / Luppet** | `.vrm` 0.0 | **Yes** | Import directly as a local `.vrm` character. |
| **VTube Studio (VTS)** | `.vts` / `.moc3` | **No (2D Only)** | VTS only supports 2D Live2D rigs, not 3D `.vrm` avatars. |

### C. Streamer PC Requirements (Local / OBS Usage)
- **OS**: Windows 10 / 11 (64-bit) or macOS 12+
- **GPU**: WebGL 2.0 / DirectX 11 capable GPU (GTX 1050 Ti / RX 570 / Apple M1 or newer recommended for 60 FPS gaming + OBS)
- **RAM**: 8 GB minimum (16 GB recommended while gaming + streaming)
- **Local Converter Dependencies**: Python `3.9–3.12` + Blender `4.2+` or `5.1`
- **Tracking Gear**: Microphone only (for lip-sync + auto-blink + expression hotkeys), or 720p+ Webcam / iPhone FaceID for full head & eye tracking in VNyan/VSeeFace.

### D. Public Web Server Hosting Requirements (Production Launch)
- **Compute**: **2–4+ vCPU** and **4–8 GB RAM** (headless Blender uses ~450–700 MB RAM for ~4–8s per active conversion; no GPU needed on the server!).
- **Storage**: 10+ GB SSD (temporary jobs are auto-purged after `JOB_TTL_HOURS=6`).
- **Hosting Platforms**: Any Docker VPS or container host (**Railway**, **Render**, **Fly.io**, **Hetzner**, **DigitalOcean**, **AWS ECS/EC2**). *Do not deploy on 128 MB serverless edge functions because headless Blender requires ~500 MB binary/heap.*
- **Reverse Proxy (Nginx / Caddy / Cloudflare)**:
  - Set `client_max_body_size 64M;` for `.zip` 3D uploads.
  - Enable WebSocket `Upgrade` headers on `/ws/obs`.
  - Set proxy read timeout to `180s` for `/api/convert/*`.

---

## 3. Quick Start

### Run Locally (Windows)
Double-click **`START_OBS_STUDIO.bat`** (or **`APPLY_TO_OBS.bat`** to auto-attach to OBS Studio), or run:
```powershell
pip install -r requirements.txt
python -m uvicorn app.server:app --host 127.0.0.1 --port 8765
```
Open:
- **Web Converter & Requirements Guide**: `http://127.0.0.1:8765/`
- **OBS Keybind Control Dock**: `http://127.0.0.1:8765/dock`
- **OBS Transparent Browser Source**: `http://127.0.0.1:8765/obs`

### Deploy Publicly with Docker
```bash
cp .env.example .env
# Optional: set ROBLOX_OPEN_CLOUD_API_KEY in .env for 1-click visitor conversions
docker compose up --build -d
```
Verify readiness at `http://localhost:8765/api/health`.

---

## 4. Connecting VMC Protocol Output (`127.0.0.1:39539`) to VSeeFace, Warudo & VNyan

RBLX2VRM Studio includes a built-in **VMC Performer OSC Sender** in the right-hand **VMC OSC Output (UDP)** panel:

1. **Load your converted `.vrm` into your target VTuber app and enable VMC Receiver on UDP port `39539`:**
   - **VSeeFace**: Load your `.vrm` &rarr; **General Settings &rarr; OSC/VMC receiver** &rarr; check **Track face features / Track hands / Track body** (or **Receive** on Port `39539`).
   - **Warudo**: Place your `.vrm` in `StreamingAssets/Characters` &rarr; select **VMC Receiver** as your motion capture blueprint on Port `39539`.
   - **VNyan**: Load your `.vrm` &rarr; **Settings &rarr; VMC / Motion** &rarr; enable **VMC Receiver** on Port `39539`.
2. **Start Streaming from RBLX2VRM Studio:**
   - **When running RBLX2VRM Studio locally (`http://127.0.0.1:8765/`)**: No extra bridge script is required! The FastAPI backend's `/ws/vmc` endpoint transmits binary OSC UDP bundles directly to `127.0.0.1:39539` (or a 2-PC LAN IP). Click **Enable VMC Stream (39539)** (and optionally **Enable Webcam Tracking**).
   - **When visiting a remote / cloud-hosted RBLX2VRM Studio website**: Browsers block raw UDP sockets directly, so launch the lightweight local WebSocket-to-UDP bridge on your PC (also included inside every downloaded `.ZIP` Starter Pack):
     ```bash
     pip install websockets
     python scripts/vmc_udp_bridge.py --ws-port 39540 --udp-host 127.0.0.1 --udp-port 39539
     ```
     Set **WS Relay URL** in the web UI to `ws://127.0.0.1:39540` and click **Enable VMC Stream (39539)**.

