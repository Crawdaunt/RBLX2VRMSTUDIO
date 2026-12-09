# Production Deployment, Resource Integrity & Terms-of-Service Compliance Checklist

This document lists everything required to deploy **RBLX2VRM Studio** publicly while securing the integrity of every resource and complying with the Terms of Service (ToS) and licenses of every platform involved.

---

## Part 1 — What You Need to Deploy Publicly

1. **Container / VPS Host (No GPU Required)**
   - **Compute**: `2–4+ vCPU`, `4–8 GB RAM`, `10+ GB SSD` (each headless Blender rigging job uses ~450–700 MB RAM for ~4–8 seconds).
   - **Recommended Hosts**: Railway, Render (Docker Web Service), Fly.io (`performance-2x` / `4GB`), Hetzner Cloud (`CX32`), DigitalOcean Droplet, or AWS ECS/EC2. *(Avoid 128 MB serverless edge workers—Blender requires native Linux x86_64 + ~500 MB heap.)*
2. **Domain + HTTPS Reverse Proxy (Cloudflare / Caddy / Nginx)**
   - TLS certificate (`https://`) is mandatory so visitor-supplied Open Cloud API keys and WebSocket frames (`wss://`) are encrypted in transit.
   - Nginx/Proxy settings:
     - `client_max_body_size 64M;`
     - `proxy_read_timeout 180s;`
     - WebSocket upgrade headers (`Upgrade` & `Connection "upgrade"`) on `/ws/obs`.
3. **Environment Secrets (`.env` — Never Committed to Git)**
   - `ROBLOX_OPEN_CLOUD_API_KEY` *(Optional)*: Set a dedicated, least-privilege Roblox Open Cloud key if you want 1-click username conversions without asking visitors for a key; leave blank if you prefer each visitor to supply their own key or upload Roblox Studio `.obj`/`.zip` exports.
   - `MAX_CONCURRENT_JOBS=2` (prevents CPU/RAM exhaustion).
   - `MAX_UPLOAD_MB=64` & `JOB_TTL_HOURS=6` (caps disk usage and auto-deletes temporary user models).
   - `RATE_LIMIT_LOOKUP_PER_MIN=30` & `RATE_LIMIT_CONVERT_PER_MIN=10` (prevents automated scraping/abuse).

---

## Part 2 — Securing the Integrity of Every Resource

| Resource Layer | Threat / Risk | Integrity Control Implemented & Deployment Action |
| :--- | :--- | :--- |
| **1. Roblox CDN 3D Assets (`*.rbxcdn.com`)** | SSRF or tampered manifest URLs pointing to internal IPs (`169.254.169.254` / `localhost`) | `app/roblox_client.py` strictly validates every manifest URL against `https://*.rbxcdn.com` and enforces regex `^[A-Za-z0-9_-]{8,128}$` on all `obj`/`mtl`/`texture` hashes before fetching over HTTPS. |
| **2. User `.zip` / `.obj` Uploads** | Path traversal (`../../`), zip bombs, arbitrary executable uploads | `app/server.py` enforces an explicit extension allowlist (`.obj, .mtl, .png, .jpg, .jpeg, .zip, .glb, .gltf, .fbx`), strips all archive directory components (`Path(member.filename).name`), caps archives at `64` files and `64 MB` total uncompressed size, and validates `job_id` against `^[0-9a-f]{12}$`. |
| **3. Open Cloud API Keys** | Credential leakage in logs, git, Referer headers, or disk | `.gitignore` blocks `.env` and `obs_config.json`; visitor keys are held transiently in RAM for a single request and never logged; `Referrer-Policy: no-referrer` and `X-Content-Type-Options: nosniff` headers prevent cross-origin URL/token leakage. |
| **4. Frontend JS Libraries (`Three.js`, `@pixiv/three-vrm`)** | Supply-chain / CDN tampering on `cdn.jsdelivr.net` | Pin exact versions (`three@0.169.0` and exact `@pixiv/three-vrm@3.x.y`), or vendor the two ESM bundles locally under `/static/vendor/` with Subresource Integrity (`integrity="sha384-..."`) and a strict `Content-Security-Policy` header (`script-src 'self'`). |
| **5. Headless Blender Execution** | Untrusted mesh parser memory spike or hang | Runs in an isolated subprocess with a hard `180s` timeout (`subprocess.run(..., timeout=180)`), concurrency semaphore (`MAX_CONCURRENT_JOBS`), and non-root container recommended in Docker (`USER 1000:1000`). |
| **6. Temporary User Models (`jobs/`)** | Unauthorized enumeration or indefinite retention | 48-bit random hex `job_id`s + automatic TTL deletion (`JOB_TTL_HOURS=6`) purge raw meshes and `.vrm` outputs automatically. |

---

## Part 3 — Third-Party Terms of Service (ToS) & License Compliance

1. **Roblox Terms of Use, Open Cloud API Terms & UGC Creator Rights**
   - **No False Affiliation**: Keep the visible disclaimer on your landing page (*"Independent creator tool — not affiliated with, endorsed, or sponsored by Roblox Corporation"*). Do not use official Roblox logos as your site logo.
   - **Respect UGC Creator Copyright**: Marketplace items (hair, outfits, Dynamic Heads, plushies) belong to their creators. RBLX2VRM Studio requires an explicit **Ownership / Permission Attestation** checkbox before conversion, embeds `allowedUserName: "OnlyAuthor"`, `commercialUssageName: "Disallow"`, and `licenseName: "Redistribution_Prohibited"` in every VRM's metadata, and includes `ATTRIBUTION_AND_TOS.txt` in every `.ZIP` download.
   - **Anti-Scraping & Rate Limits**: Never remove the per-IP rate limiter (`RATE_LIMIT_LOOKUP_PER_MIN` / `RATE_LIMIT_CONVERT_PER_MIN`) or offer bulk/batch scraping of arbitrary players' avatars. Respect HTTP `429` responses from Roblox APIs.
   - **DMCA / Takedown Contact**: When hosting publicly, list a contact email (e.g., `dmca@yourdomain.com`) in your site footer or GitHub repo so UGC creators can request blocks if someone abuses their assets, and do not permanently host a public gallery of third-party users' converted `.vrm` files.
2. **Blender Foundation (`GPL-2.0-or-later` / `GPL-3.0`)**
   - Invoking unmodified `blender --background` via CLI subprocess over `.obj`/`.glb` files keeps your web service cleanly separated, and `app/blender_rig.py` is published open-source in this repository with an explicit GPL-compatibility notice in `LICENSE`.
3. **jsDelivr CDN ToS (If Not Self-Hosting Vendor JS)**
   - jsDelivr permits free production open-source library delivery (`three`, `@pixiv/three-vrm`), but prohibits using jsDelivr as a generic media/avatar CDN. All `.vrm` and `.zip` files are served directly from your own backend, complying 100%.
4. **VRM Consortium / Pixiv (`MIT`) & OBS Studio (`GPL-2.0-or-later`)**
   - Fully satisfied by keeping `LICENSE` and `THIRD_PARTY_NOTICES.md` in the repository and inside distributed builds.
