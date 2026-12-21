"""Reload and update the live RBLX2VRM OBS overlay + backend without closing OBS Studio."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request


PROJECT_DIR = Path(__file__).resolve().parent.parent
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8765
BASE_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"


def is_obs_running() -> bool:
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq obs64.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return "obs64.exe" in (res.stdout or "").lower()
    except Exception:
        return False


def find_listening_pids(port: int) -> list[int]:
    """Return PIDs listening on the given local TCP port on Windows."""
    pids: set[int] = set()
    try:
        res = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        pattern = re.compile(rf":{port}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.IGNORECASE)
        for line in (res.stdout or "").splitlines():
            m = pattern.search(line)
            if m:
                pid = int(m.group(1))
                if pid > 0:
                    pids.add(pid)
    except Exception:
        pass
    return sorted(pids)


def is_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def http_get_json(path: str, timeout: float = 3.0) -> dict | None:
    try:
        req = urllib.request.Request(f"{BASE_URL}{path}", headers={"Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def wait_for_health(max_seconds: float = 8.0) -> bool:
    deadline = time.monotonic() + max_seconds
    while time.monotonic() < deadline:
        data = http_get_json("/api/health", timeout=1.5)
        if data and data.get("ok"):
            return True
        time.sleep(0.4)
    return False


def stop_pids(pids: list[int]) -> None:
    for pid in pids:
        subprocess.run(
            ["taskkill", "/F", "/PID", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
        )


def start_backend_detached() -> None:
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.server:app", "--host", SERVER_HOST, "--port", str(SERVER_PORT)],
        cwd=str(PROJECT_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Update & reload RBLX2VRM OBS overlay.")
    parser.add_argument(
        "--reload-only",
        action="store_true",
        help="Only push live browser reload to /obs and /dock without restarting the backend.",
    )
    parser.add_argument(
        "--target",
        choices=("all", "obs", "dock"),
        default="all",
        help="Which overlay clients to reload.",
    )
    args = parser.parse_args()

    obs_running = is_obs_running()
    print(f"[RBLX2VRM] OBS Studio: {'RUNNING' if obs_running else 'Not running'}")

    if not args.reload_only:
        pids = find_listening_pids(SERVER_PORT)
        if pids:
            print(f"[RBLX2VRM] Restarting backend server on port {SERVER_PORT} (PID: {pids}) ...")
            stop_pids(pids)
            time.sleep(0.5)
        else:
            print(f"[RBLX2VRM] No backend running on port {SERVER_PORT}.")

        if obs_running and pids:
            # Prefer OBS Lua's watchdog respawn so Win32 global hotkeys & Bongo input stay on the user's real desktop
            print("[RBLX2VRM] Waiting for OBS plugin auto-restart (keeps global hotkeys active) ...")
            ready = wait_for_health(max_seconds=7.5)
        else:
            ready = False

        if not ready:
            print("[RBLX2VRM] Starting RBLX2VRM backend in background ...")
            start_backend_detached()
            ready = wait_for_health(max_seconds=10.0)

        if not ready:
            print("[!] ERROR: Backend failed to respond on http://127.0.0.1:8765/api/health")
            return 1

        # Give OBS Browser Source / Dock WebSockets a moment to reconnect before sending live reload
        time.sleep(1.2)
    else:
        if not wait_for_health(max_seconds=3.0):
            print("[!] ERROR: Server is not running on http://127.0.0.1:8765. Run without --reload-only.")
            return 1

    reload_res = http_get_json(f"/api/obs/reload?target={args.target}", timeout=3.0)
    if reload_res and reload_res.get("ok"):
        print(
            f"[RBLX2VRM] Sent live reload ('{reload_res['target']}') to "
            f"{reload_res.get('clients', 0)} connected overlay/dock client(s)."
        )
    else:
        print("[!] Note: /api/obs/reload returned no response (OBS Lua will still auto-refresh the source).")

    state_res = http_get_json("/api/obs/state", timeout=3.0)
    if state_res and state_res.get("state"):
        st = state_res["state"]
        hk_map = st.get("hotkey_status") or {}
        hk_ok = sum(1 for v in hk_map.values() if v)
        mic_name = (st.get("mic") or {}).get("active_device_name") or "Unknown"
        print(f"[RBLX2VRM] Model:  {st.get('vrm_name', 'Suspeeek.vrm')}")
        print(f"[RBLX2VRM] Pose:   {st.get('pose', 'apose')} | Expression: {st.get('expression', 'neutral')}")
        print(f"[RBLX2VRM] Mic:    {mic_name}")
        print(f"[RBLX2VRM] Keys:   {hk_ok}/{len(hk_map)} global hotkeys registered")

    if not obs_running:
        print("[RBLX2VRM] Tip: Open OBS Studio (or run APPLY_TO_OBS.bat if the source is missing).")

    print("[RBLX2VRM] Done! Your OBS overlay is up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
