"""Automatically patch OBS Studio's 'Screen gw belike' scene, Lua plugin, and Keybinds Dock, then launch OBS."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import uuid


PROJECT_DIR = Path(__file__).resolve().parent.parent
LUA_PLUGIN_PATH = (PROJECT_DIR / "obs_plugin" / "rblx2vrm_obs_plugin.lua").as_posix()
OBS_EXE = Path(r"C:\Program Files\obs-studio\bin\64bit\obs64.exe")

SOURCE_NAME = "RBLX2VRM Avatar"
TARGET_SCENE = ""  # Empty = auto-detect active OBS scene unless --scene is passed
DOCK_TITLE = "RBLX2VRM Keybinds"
DOCK_URL = "http://127.0.0.1:8765/dock"
OVERLAY_URL = "http://127.0.0.1:8765/obs"

DEFAULT_LUA_HOTKEYS = {
    "rblx2vrm_expr_neutral":   [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_1", "shift": False}],
    "rblx2vrm_expr_joy":       [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_2", "shift": False}],
    "rblx2vrm_expr_fun":       [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_3", "shift": False}],
    "rblx2vrm_expr_angry":     [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_4", "shift": False}],
    "rblx2vrm_expr_sorrow":    [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_5", "shift": False}],
    "rblx2vrm_expr_wink_l":    [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_6", "shift": False}],
    "rblx2vrm_expr_wink_r":    [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_7", "shift": False}],
    "rblx2vrm_expr_surprised": [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_8", "shift": False}],
    "rblx2vrm_pose_wave":      [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_9", "shift": False}],
    "rblx2vrm_pose_bounce":    [{"alt": True, "command": False, "control": False, "key": "OBS_KEY_0", "shift": False}],
}


def is_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def ensure_server_running() -> None:
    if is_port_open("127.0.0.1", 8765):
        print("[RBLX2VRM] Server already running on http://127.0.0.1:8765")
        return
    print("[RBLX2VRM] Starting RBLX2VRM server on http://127.0.0.1:8765 ...")
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.server:app", "--host", "127.0.0.1", "--port", "8765"],
        cwd=str(PROJECT_DIR),
        creationflags=creationflags,
    )
    for _ in range(25):
        if is_port_open("127.0.0.1", 8765):
            print("[RBLX2VRM] Server is ready!")
            return
        time.sleep(0.25)


def is_obs_running() -> bool:
    res = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq obs64.exe", "/NH"],
        capture_output=True,
        text=True,
    )
    return "obs64.exe" in res.stdout.lower()


def close_obs_gracefully() -> None:
    if not is_obs_running():
        return
    print("[RBLX2VRM] Closing running OBS Studio gracefully so it saves current scenes...")
    subprocess.run(["taskkill", "/IM", "obs64.exe"], capture_output=True)
    for _ in range(40):
        if not is_obs_running():
            time.sleep(0.6)
            return
        time.sleep(0.25)
    raise RuntimeError(
        "OBS Studio is still open (possibly showing a confirmation dialog). Please close OBS manually and run again."
    )


def patch_scene_collection(scene_file: Path, target_scene: str, dry_run: bool = False) -> dict:
    data = json.loads(scene_file.read_text(encoding="utf-8"))
    prev_ver = data.get("DesktopAudioDevice1", {}).get("prev_ver", 537001986)

    # 1. Ensure browser_source "RBLX2VRM Avatar" exists in data["sources"]
    sources = data.setdefault("sources", [])
    existing_src = next((s for s in sources if s.get("name") == SOURCE_NAME), None)
    if existing_src is None:
        src_uuid = str(uuid.uuid4())
        existing_src = {
            "prev_ver": prev_ver,
            "name": SOURCE_NAME,
            "uuid": src_uuid,
            "id": "browser_source",
            "versioned_id": "browser_source",
            "settings": {
                "url": OVERLAY_URL,
                "width": 900,
                "height": 900,
                "fps": 60,
                "fps_custom": True,
                "shutdown": False,
                "restart_when_active": False,
                "css": "html, body { background-color: rgba(0, 0, 0, 0) !important; margin: 0px auto; overflow: hidden; }",
            },
            "mixers": 0,
            "sync": 0,
            "flags": 0,
            "volume": 1.0,
            "balance": 0.5,
            "enabled": True,
            "muted": True,
            "push-to-mute": False,
            "push-to-mute-delay": 0,
            "push-to-talk": False,
            "push-to-talk-delay": 0,
            "hotkeys": {"ObsBrowser.Refresh": []},
            "deinterlace_mode": 0,
            "deinterlace_field_order": 0,
            "monitoring_type": 0,
            "private_settings": {},
        }
        sources.append(existing_src)
    else:
        src_uuid = existing_src.setdefault("uuid", str(uuid.uuid4()))
        existing_src["settings"].update({
            "url": OVERLAY_URL,
            "width": 900,
            "height": 900,
            "fps": 60,
            "fps_custom": True,
            "shutdown": False,
            "restart_when_active": False,
        })

    # 2. Find target scene (or active OBS scene if target_scene is empty) and add/update scene item on top
    if not target_scene:
        target_scene = data.get("current_program_scene") or data.get("current_scene") or ""
        if not target_scene:
            first_sc = next((s.get("name") for s in sources if s.get("id") == "scene"), "")
            target_scene = first_sc

    scene_obj = next(
        (s for s in sources if s.get("id") == "scene" and s.get("name") == target_scene),
        None,
    )
    if scene_obj is None:
        avail = [s.get("name") for s in sources if s.get("id") == "scene"]
        raise ValueError(f"Scene '{target_scene}' not found in {scene_file.name}. Available: {avail}")

    sc_settings = scene_obj.setdefault("settings", {})
    items = sc_settings.setdefault("items", [])
    existing_item = next((it for it in items if it.get("name") == SOURCE_NAME), None)

    if existing_item is None:
        max_id = max([int(it.get("id", 0)) for it in items] + [int(sc_settings.get("id_counter", 0))])
        new_id = max_id + 1
        sc_settings["id_counter"] = new_id
        new_item = {
            "name": SOURCE_NAME,
            "source_uuid": src_uuid,
            "visible": True,
            "locked": False,
            "rot": 0.0,
            "scale_ref": {"x": 1920.0, "y": 1080.0},
            "align": 5,
            "bounds_type": 0,
            "bounds_align": 0,
            "bounds_crop": False,
            "crop_left": 0,
            "crop_top": 0,
            "crop_right": 0,
            "crop_bottom": 0,
            "id": new_id,
            "group_item_backup": False,
            "pos": {"x": 1360.0, "y": 540.0},
            "pos_rel": {"x": 0.7407407164573669, "y": 0.0},
            "scale": {"x": 0.60, "y": 0.60},
            "scale_rel": {"x": 0.60, "y": 0.60},
            "bounds": {"x": 0.0, "y": 0.0},
            "bounds_rel": {"x": 0.0, "y": 0.0},
            "scale_filter": "disable",
            "blend_method": "default",
            "blend_type": "normal",
            "show_transition": {"duration": 300},
            "hide_transition": {"duration": 300},
            "private_settings": {},
        }
        items.append(new_item)
        sc_hotkeys = scene_obj.setdefault("hotkeys", {})
        sc_hotkeys.setdefault(f"libobs.show_scene_item.{new_id}", [])
        sc_hotkeys.setdefault(f"libobs.hide_scene_item.{new_id}", [])
    else:
        existing_item["source_uuid"] = src_uuid
        existing_item["visible"] = True
        # Move to top if not already topmost
        items.remove(existing_item)
        items.append(existing_item)

    # 3. Set "Screen gw belike" as the active scene
    data["current_scene"] = target_scene
    data["current_program_scene"] = target_scene

    # 4. Register Lua plugin in modules -> scripts-tool with default Alt+1..Alt+0 hotkeys
    modules = data.setdefault("modules", {})
    scripts_list = modules.setdefault("scripts-tool", [])
    existing_script = next(
        (sc for sc in scripts_list if Path(sc.get("path", "")).name == "rblx2vrm_obs_plugin.lua"),
        None,
    )
    script_settings = {
        "server_url": "http://127.0.0.1:8765",
        "target_scene_name": target_scene,
        "source_name": SOURCE_NAME,
        "source_width": 900,
        "source_height": 900,
        "auto_apply_on_load": True,
        "hotkeys_initialized": True,
        **DEFAULT_LUA_HOTKEYS,
    }
    if existing_script is None:
        scripts_list.append({
            "path": LUA_PLUGIN_PATH,
            "settings": script_settings,
        })
    else:
        existing_script["path"] = LUA_PLUGIN_PATH
        existing_script.setdefault("settings", {}).update(script_settings)

    if not dry_run:
        backup = scene_file.with_suffix(".json.bak_rblx2vrm")
        shutil.copy2(scene_file, backup)
        scene_file.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
        print(f"[RBLX2VRM] Patched scene '{target_scene}' in {scene_file} (backup: {backup.name})")

    return data


def patch_user_ini(user_ini: Path, dry_run: bool = False) -> None:
    if not user_ini.is_file():
        return
    raw = user_ini.read_text(encoding="utf-8", errors="replace")
    lines = raw.splitlines()
    found_extra = False
    new_lines = []

    for line in lines:
        if line.startswith("ExtraBrowserDocks="):
            found_extra = True
            val = line.split("=", 1)[1].strip()
            try:
                docks = json.loads(val) if val else []
            except Exception:
                docks = []
            if not any(d.get("url") == DOCK_URL or d.get("title") == DOCK_TITLE for d in docks):
                docks.append({
                    "title": DOCK_TITLE,
                    "url": DOCK_URL,
                    "uuid": uuid.uuid4().hex,
                })
            new_lines.append("ExtraBrowserDocks=" + json.dumps(docks, ensure_ascii=False))
        else:
            new_lines.append(line)

    if not found_extra:
        # Insert under [BasicWindow]
        out = []
        inserted = False
        for line in new_lines:
            out.append(line)
            if line.strip() == "[BasicWindow]" and not inserted:
                docks = [{"title": DOCK_TITLE, "url": DOCK_URL, "uuid": uuid.uuid4().hex}]
                out.append("ExtraBrowserDocks=" + json.dumps(docks, ensure_ascii=False))
                inserted = True
        new_lines = out

    if not dry_run:
        backup = user_ini.with_suffix(".ini.bak_rblx2vrm")
        shutil.copy2(user_ini, backup)
        user_ini.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        print(f"[RBLX2VRM] Added '{DOCK_TITLE}' Custom Browser Dock to {user_ini.name}")


def resolve_active_scene_file(obs_dir: Path) -> Path:
    user_ini = obs_dir / "user.ini"
    scene_file_name = "Untitled.json"
    if user_ini.is_file():
        for line in user_ini.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("SceneCollectionFile="):
                val = line.split("=", 1)[1].strip()
                if val:
                    scene_file_name = val if val.endswith(".json") else f"{val}.json"
                break
    candidate = obs_dir / "basic" / "scenes" / scene_file_name
    if candidate.is_file():
        return candidate
    all_json = sorted((obs_dir / "basic" / "scenes").glob("*.json"))
    if not all_json:
        raise FileNotFoundError(f"No OBS scene collections found in {obs_dir / 'basic' / 'scenes'}")
    return all_json[0]


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply RBLX2VRM Avatar & Keybinds to OBS Studio")
    parser.add_argument("--scene", default=TARGET_SCENE, help="Target OBS scene name")
    parser.add_argument("--dry-run", action="store_true", help="Validate patch without writing or restarting OBS")
    parser.add_argument("--no-launch", action="store_true", help="Patch files without launching OBS")
    args = parser.parse_args()

    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA environment variable not found.")
    obs_dir = Path(appdata) / "obs-studio"
    scene_file = resolve_active_scene_file(obs_dir)
    user_ini = obs_dir / "user.ini"

    if args.dry_run:
        patched = patch_scene_collection(scene_file, args.scene, dry_run=True)
        patch_user_ini(user_ini, dry_run=True)
        sc = next(s for s in patched["sources"] if s.get("id") == "scene" and s.get("name") == args.scene)
        print(
            f"[DRY-RUN OK] Scene '{args.scene}' items count: {len(sc['settings']['items'])}, "
            f"top item: {sc['settings']['items'][-1]['name']}, "
            f"scripts-tool count: {len(patched['modules']['scripts-tool'])}"
        )
        return 0

    ensure_server_running()
    close_obs_gracefully()
    patch_scene_collection(scene_file, args.scene, dry_run=False)
    patch_user_ini(user_ini, dry_run=False)

    if not args.no_launch:
        if not OBS_EXE.is_file():
            raise FileNotFoundError(f"OBS executable not found at {OBS_EXE}")
        cmd = [str(OBS_EXE)]
        if args.scene:
            cmd.extend(["--scene", args.scene])
        print("[RBLX2VRM] Launching OBS Studio...")
        subprocess.Popen(cmd, cwd=str(OBS_EXE.parent))
        print("[RBLX2VRM] Done! OBS Studio is opening with RBLX2VRM Avatar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
