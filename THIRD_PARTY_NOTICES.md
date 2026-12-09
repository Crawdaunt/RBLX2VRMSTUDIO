# Third-Party Notices, Trademarks & Open-Source Licenses

## 1. Roblox Trademark & UGC Creator Intellectual Property Notice
- **Non-Affiliation**: **RBLX2VRM Studio** is an independent, community-built creator tool and is **not** affiliated with, endorsed, sponsored, or approved by **Roblox Corporation**. *Roblox* and related marks are registered trademarks of Roblox Corporation.
- **Avatar & UGC Ownership**: 3D meshes, textures, Dynamic Heads, and Marketplace accessories fetched via Roblox APIs or exported from Roblox Studio remain the intellectual property of their respective UGC creators and/or Roblox Corporation.
- **Permitted Personal Use**: Exported `.vrm` files embed `allowedUserName: "OnlyAuthor"`, `commercialUssageName: "Disallow"`, and `licenseName: "Redistribution_Prohibited"`. Users must only convert avatars/items they own or have permission to use for personal VTubing/streaming and must **never** resell or redistribute third-party Roblox UGC assets on 3D marketplaces (Booth, Gumroad, Unity Asset Store, etc.).

## 2. Third-Party Software & Libraries Used
| Component | Role in RBLX2VRM Studio | License | Compliance Method |
| :--- | :--- | :--- | :--- |
| **Blender** (`4.2+ / 5.1`) | Headless CLI subprocess (`blender --background`) for rigging & shape keys | `GPL-2.0-or-later` / `GPL-3.0` | Invoked via CLI subprocess over temporary `.obj`/`.glb` files; no Blender binaries are modified or bundled in this repository. `app/blender_rig.py` is dual MIT / GPL-2.0-or-later compatible. |
| **Three.js** (`0.169.0`) | Browser WebGL 3D rendering engine | `MIT` | Loaded via ESM importmap (or self-hosted `/static/vendor`). |
| **`@pixiv/three-vrm`** (`v3`) | Browser VRM 0.0 loader, MToon shader & spring bones | `MIT` | Loaded via ESM importmap (Pixiv Inc.). |
| **VRM 0.0 / UniVRM Specification** | Target `.vrm` JSON/GLB schema (`UniVRM-0.115.0` format) | `MIT` (VRM Consortium) | Clean-room JSON/binary glTF writer in `app/glb_to_vrm.py`. |
| **OBS Studio (`obslua`)** | User-loaded Lua script in `OBS -> Tools -> Scripts` | `GPL-2.0-or-later` | `obs_plugin/rblx2vrm_obs_plugin.lua` uses OBS's public `obslua` scripting API and is distributed as open-source Lua source. |
| **FastAPI / Uvicorn / Pydantic** | Python async HTTP & WebSocket backend | `MIT` / `BSD-3-Clause` | Installed via `pip` from PyPI (`requirements.txt`). |
| **NumPy / SciPy / Pillow / Requests** | Matrix math, FFT vowel estimation, texture compositing, HTTPS client | `BSD-3-Clause` / `HPND` / `Apache-2.0` | Installed via `pip` from PyPI (`requirements.txt`). |
| **python-sounddevice** (Optional, Local Windows) | Local OBS microphone capture via PortAudio | `MIT` (PortAudio: `MIT`-like) | Optional local dependency; omitted automatically on Linux cloud containers. |
