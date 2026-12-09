"""End-to-end Roblox Avatar -> VTuber VRM conversion pipeline."""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from app.glb_to_vrm import convert_glb_to_vrm
from app.roblox_client import download_avatar_3d, lookup_user
from app.texture_prep import detect_face_layout, prepare_obj_materials, save_face_layout


APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent
BLENDER_SCRIPT = APP_DIR / "blender_rig.py"


def find_blender_executable() -> str:
    env_path = os.environ.get("BLENDER_EXE")
    if env_path and Path(env_path).is_file():
        return env_path

    in_path = shutil.which("blender")
    if in_path:
        return in_path

    candidates = sorted(
        glob.glob(r"C:\Program Files\Blender Foundation\Blender *\blender.exe"),
        reverse=True,
    )
    if candidates:
        return candidates[0]

    raise FileNotFoundError(
        "Blender executable not found. Install Blender 4.0+ or set BLENDER_EXE environment variable."
    )


@dataclass
class ConversionOptions:
    target_height: float = 1.50
    shader_mode: str = "mtoon"  # mtoon | unlit | standard
    enable_face_rig: bool = True
    enable_spring_bones: bool = True
    mouth_style: str = "cat"  # cat | standard
    title: str = "Roblox VTuber Avatar"
    author: str = "RBLX2VRM Studio"


def convert_raw_dir_to_vrm(
    raw_dir: Path,
    work_dir: Path,
    vrm_filename: str,
    opts: ConversionOptions,
) -> Dict[str, Any]:
    """Convert raw 3D files in raw_dir (.obj/.mtl/.png or .glb/.gltf/.fbx) into a .vrm."""
    work_dir.mkdir(parents=True, exist_ok=True)

    obj_files = list(raw_dir.glob("*.obj"))
    other_3d = (
        list(raw_dir.glob("*.glb"))
        + list(raw_dir.glob("*.gltf"))
        + list(raw_dir.glob("*.fbx"))
    )

    face_layout_path = work_dir / "face_layout.json"
    mat_info_path = work_dir / "mat_info.json"

    if obj_files:
        input_model, _, mat_info = prepare_obj_materials(raw_dir, work_dir, obj_files[0].name)
        mat_info_path.write_text(json.dumps(mat_info, indent=2), encoding="utf-8")
        fl = detect_face_layout(input_model, work_dir, mat_info)
        save_face_layout(fl, face_layout_path)
    elif other_3d:
        input_model = other_3d[0]
        mat_info_path.write_text("{}", encoding="utf-8")
        face_layout_path.write_text('{"found": false}', encoding="utf-8")
    else:
        raise FileNotFoundError("No supported 3D file (.obj, .glb, .gltf, .fbx) found in input.")

    rigged_glb = work_dir / "rigged.glb"
    rig_meta_path = work_dir / "rig_meta.json"
    stem = Path(vrm_filename).stem
    safe_name = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in stem).strip("_") or "avatar"
    safe_name += ".vrm"
    vrm_out = work_dir / safe_name

    blender_exe = find_blender_executable()
    cmd = [
        blender_exe,
        "--background",
        "--python",
        str(BLENDER_SCRIPT),
        "--",
        "--input",
        str(input_model),
        "--output",
        str(rigged_glb),
        "--meta",
        str(rig_meta_path),
        "--face-layout",
        str(face_layout_path),
        "--mat-info",
        str(mat_info_path),
        "--target-height",
        f"{opts.target_height:.3f}",
        "--enable-face-rig",
        "1" if opts.enable_face_rig else "0",
        "--enable-spring-bones",
        "1" if opts.enable_spring_bones else "0",
        "--mouth-style",
        opts.mouth_style,
    ]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not rigged_glb.is_file():
        raise RuntimeError(
            f"Blender rigging failed (code {proc.returncode}).\nSTDOUT:\n{proc.stdout[-1500:]}\nSTDERR:\n{proc.stderr[-1500:]}"
        )

    rig_meta = json.loads(rig_meta_path.read_text(encoding="utf-8"))
    vrm_summary = convert_glb_to_vrm(
        glb_path=rigged_glb,
        vrm_path=vrm_out,
        rig_meta=rig_meta,
        title=opts.title,
        author=opts.author,
        shader_mode=opts.shader_mode,
    )

    return {
        **vrm_summary,
        "vrm_filename": safe_name,
        "rig_meta": rig_meta,
    }


def convert_roblox_username_to_vrm(
    username_or_id: str,
    api_key: str,
    job_dir: Path,
    opts: Optional[ConversionOptions] = None,
) -> Dict[str, Any]:
    """Full pipeline: Lookup Roblox user -> Download 3D avatar -> Auto-Rig -> Export VRM."""
    user_info = lookup_user(username_or_id)
    user_id = user_info["userId"]
    username = user_info["username"]

    if opts is None:
        opts = ConversionOptions(title=username, author=username)
    elif opts.title == "Roblox VTuber Avatar":
        opts.title = username

    raw_dir = job_dir / "raw_3d"
    work_dir = job_dir / "work"

    dl_info = download_avatar_3d(user_id=user_id, api_key=api_key, dest_dir=raw_dir)
    result = convert_raw_dir_to_vrm(raw_dir, work_dir, f"{username}.vrm", opts)
    result["user"] = user_info
    result["textures_downloaded"] = len(dl_info.get("textures", []))
    return result
