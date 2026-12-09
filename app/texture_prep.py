"""Material cleanup and facial feature detection for Roblox OBJ/MTL exports."""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image


@dataclass
class Region3D:
    center: List[float]
    min_pt: List[float]
    max_pt: List[float]
    width: float
    height: float


@dataclass
class FaceLayout:
    found: bool
    skin_rgb: List[float]
    head_min: List[float]
    head_max: List[float]
    front_z: float
    left_eye: Optional[Region3D] = None
    right_eye: Optional[Region3D] = None
    mouth: Optional[Region3D] = None


def _resolve_tex_path(tex_ref: str, base_dir: Path) -> Optional[Path]:
    """Find a texture file referenced in an MTL file (with or without .png extension)."""
    tex_ref = tex_ref.strip().strip('"')
    candidates = [
        base_dir / tex_ref,
        base_dir / f"{tex_ref}.png",
        base_dir / f"{tex_ref}.jpg",
        base_dir / Path(tex_ref).name,
        base_dir / f"{Path(tex_ref).name}.png",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def prepare_obj_materials(raw_dir: Path, work_dir: Path, obj_name: str = "avatar.obj") -> Tuple[Path, Path, Dict[str, dict]]:
    """
    Copy OBJ/MTL/textures into work_dir while fixing Roblox MTL quirks:
    - Composites `rbx_alphamode overlay` and `Player*Mtl` textures onto `Kd` skin color
      so heads/limbs don't turn invisible in Blender/glTF.
    - Strips unsupported `rbx_alphamode` lines and unnecessary `map_d` on opaque textures.
    - Preserves real alpha transparency (e.g. glasses) and records material blend modes.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    src_obj = raw_dir / obj_name
    if not src_obj.is_file():
        objs = list(raw_dir.glob("*.obj"))
        if not objs:
            raise FileNotFoundError(f"No .obj file found in {raw_dir}")
        src_obj = objs[0]

    dst_obj = work_dir / "avatar_clean.obj"
    mtl_name = None
    obj_lines: List[str] = []
    with src_obj.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.lower().startswith("mtllib "):
                mtl_name = line.split(None, 1)[1].strip()
                obj_lines.append("mtllib avatar_clean.mtl\n")
            else:
                obj_lines.append(line)
    dst_obj.write_text("".join(obj_lines), encoding="utf-8")

    # Locate source MTL
    src_mtl = None
    if mtl_name:
        cand = raw_dir / mtl_name
        if cand.is_file():
            src_mtl = cand
    if src_mtl is None:
        mtls = list(raw_dir.glob("*.mtl"))
        if mtls:
            src_mtl = mtls[0]

    dst_mtl = work_dir / "avatar_clean.mtl"
    mat_info: Dict[str, dict] = {}

    if src_mtl is None:
        dst_mtl.write_text("", encoding="utf-8")
        return dst_obj, dst_mtl, mat_info

    # Parse MTL blocks
    blocks: List[dict] = []
    cur: Optional[dict] = None
    with src_mtl.open("r", encoding="utf-8", errors="ignore") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            key = parts[0]
            val = parts[1].strip() if len(parts) > 1 else ""
            if key == "newmtl":
                if cur is not None:
                    blocks.append(cur)
                cur = {
                    "name": val,
                    "kd": [0.9, 0.9, 0.9],
                    "ka": [0.9, 0.9, 0.9],
                    "ks": [0.05, 0.05, 0.05],
                    "d": 1.0,
                    "ns": 10.0,
                    "map_kd": None,
                    "map_d": None,
                    "overlay": False,
                    "extra": [],
                }
            elif cur is not None:
                if key == "Kd":
                    cur["kd"] = [float(x) for x in val.split()[:3]]
                elif key == "Ka":
                    cur["ka"] = [float(x) for x in val.split()[:3]]
                elif key == "Ks":
                    cur["ks"] = [float(x) for x in val.split()[:3]]
                elif key == "d":
                    cur["d"] = float(val.split()[0])
                elif key == "Ns":
                    cur["ns"] = float(val.split()[0])
                elif key == "map_Kd":
                    cur["map_kd"] = val
                elif key == "map_d":
                    cur["map_d"] = val
                elif key == "rbx_alphamode":
                    if "overlay" in val.lower():
                        cur["overlay"] = True
                elif key == "Material":
                    continue  # non-standard Roblox comment line
                else:
                    cur["extra"].append(raw_line.strip())
    if cur is not None:
        blocks.append(cur)

    mtl_out: List[str] = []
    for idx, b in enumerate(blocks):
        name = b["name"]
        is_player_mat = bool(re.match(r"^Player\d*Mtl", name, re.IGNORECASE)) or b["overlay"]
        blend_mode = "OPAQUE"
        tex_out_name = None
        orig_tex_out_name = None

        src_tex = _resolve_tex_path(b["map_kd"], raw_dir) if b["map_kd"] else None
        if src_tex is not None:
            im = Image.open(src_tex).convert("RGBA")
            arr = np.array(im)
            has_alpha = bool(np.any(arr[..., 3] < 250))

            # Save unmodified RGBA copy for facial feature analysis
            orig_tex_out_name = f"tex_orig_{idx}_{name}.png"
            im.save(work_dir / orig_tex_out_name)

            if is_player_mat:
                # Composite decal / clothing over Kd skin color -> fully opaque texture
                kd_rgb = tuple(int(np.clip(c, 0.0, 1.0) * 255) for c in b["kd"])
                bg = Image.new("RGBA", im.size, (*kd_rgb, 255))
                comp = Image.alpha_composite(bg, im).convert("RGB")
                tex_out_name = f"tex_{idx}_{name}.png"
                comp.save(work_dir / tex_out_name)
                blend_mode = "OPAQUE"
            else:
                tex_out_name = f"tex_{idx}_{name}.png"
                if has_alpha:
                    im.save(work_dir / tex_out_name)
                    blend_mode = "BLEND"
                else:
                    im.convert("RGB").save(work_dir / tex_out_name)
                    blend_mode = "OPAQUE"

        mtl_out.append(f"newmtl {name}\n")
        if tex_out_name is not None:
            # Neutral white Kd when textured so Blender/glTF doesn't darken texture
            mtl_out.append("Ka 1.000000 1.000000 1.000000\n")
            mtl_out.append("Kd 1.000000 1.000000 1.000000\n")
        else:
            mtl_out.append(f"Ka {b['ka'][0]:.6f} {b['ka'][1]:.6f} {b['ka'][2]:.6f}\n")
            mtl_out.append(f"Kd {b['kd'][0]:.6f} {b['kd'][1]:.6f} {b['kd'][2]:.6f}\n")
        mtl_out.append(f"Ks {b['ks'][0]:.6f} {b['ks'][1]:.6f} {b['ks'][2]:.6f}\n")
        mtl_out.append(f"d {b['d']:.6f}\n")
        mtl_out.append(f"Ns {b['ns']:.6f}\n")
        if tex_out_name is not None:
            mtl_out.append(f"map_Kd {tex_out_name}\n")
            if blend_mode == "BLEND":
                mtl_out.append(f"map_d {tex_out_name}\n")
        mtl_out.append("\n")

        mat_info[name] = {
            "kd": b["kd"],
            "blend_mode": blend_mode,
            "is_player_mat": is_player_mat,
            "is_overlay": b["overlay"],
            "tex_file": tex_out_name,
            "orig_tex_file": orig_tex_out_name,
        }

    dst_mtl.write_text("".join(mtl_out), encoding="utf-8")
    return dst_obj, dst_mtl, mat_info


def detect_face_layout(obj_path: Path, work_dir: Path, mat_info: Dict[str, dict]) -> FaceLayout:
    """
    Analyze the Head mesh (e.g. Player1) and its face texture to locate
    exact 3D coordinates of Left Eye, Right Eye, and Mouth for procedural blink/lip-sync.
    """
    verts: List[List[float]] = []
    uvs: List[List[float]] = []
    head_tris: List[Tuple[List[int], List[int]]] = []
    head_v_indices = set()
    head_mtl_name: Optional[str] = None

    cur_group = ""
    cur_mtl = ""
    # First pass: collect vertices, UVs, and identify head group (Player1 or highest body group)
    groups_tris: Dict[str, List[Tuple[str, List[int], List[int]]]] = {}
    with obj_path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.startswith("v "):
                p = line.split()
                verts.append([float(p[1]), float(p[2]), float(p[3])])
            elif line.startswith("vt "):
                p = line.split()
                uvs.append([float(p[1]), float(p[2])])
            elif line.startswith(("g ", "o ")):
                cur_group = line.split(None, 1)[1].strip()
            elif line.startswith("usemtl "):
                cur_mtl = line.split(None, 1)[1].strip()
            elif line.startswith("f "):
                vis, tis = [], []
                for tok in line.split()[1:]:
                    parts = tok.split("/")
                    vis.append(int(parts[0]) - 1)
                    tis.append(int(parts[1]) - 1 if len(parts) > 1 and parts[1] else -1)
                if len(vis) >= 3:
                    # Fan triangulate
                    for k in range(1, len(vis) - 1):
                        groups_tris.setdefault(cur_group, []).append(
                            (cur_mtl, [vis[0], vis[k], vis[k + 1]], [tis[0], tis[k], tis[k + 1]])
                        )

    if not verts or not groups_tris:
        return FaceLayout(found=False, skin_rgb=[0.96, 0.94, 0.93], head_min=[0, 0, 0], head_max=[0, 0, 0], front_z=0.0)

    verts_np = np.array(verts, dtype=np.float64)

    # Prefer Player1 / Head group, or group whose material has overlay=True
    target_group = None
    for gname in groups_tris:
        if gname.lower() in ("player1", "head"):
            target_group = gname
            break
    if target_group is None:
        for gname, tlist in groups_tris.items():
            if tlist and mat_info.get(tlist[0][0], {}).get("is_overlay"):
                target_group = gname
                break
    if target_group is None:
        # Fallback: pick compact Player* group with highest average Y
        best_y = -1e9
        for gname, tlist in groups_tris.items():
            if gname.lower().startswith("player"):
                vidx = list({i for _, vis, _ in tlist for i in vis})
                cy = float(verts_np[vidx, 1].mean())
                if cy > best_y:
                    best_y = cy
                    target_group = gname

    if target_group is None:
        return FaceLayout(found=False, skin_rgb=[0.96, 0.94, 0.93], head_min=[0, 0, 0], head_max=[0, 0, 0], front_z=0.0)

    for mtl, vis, tis in groups_tris[target_group]:
        head_tris.append((vis, tis))
        head_v_indices.update(vis)
        if head_mtl_name is None:
            head_mtl_name = mtl

    head_pts = verts_np[list(head_v_indices)]
    hmin = head_pts.min(0)
    hmax = head_pts.max(0)
    front_z = float(hmin[2])

    minfo = mat_info.get(head_mtl_name or "", {})
    skin_rgb = list(minfo.get("kd", [0.96, 0.94, 0.93]))
    orig_tex = minfo.get("orig_tex_file")

    if not orig_tex or not uvs or not (work_dir / orig_tex).is_file():
        return FaceLayout(
            found=False,
            skin_rgb=skin_rgb,
            head_min=hmin.tolist(),
            head_max=hmax.tolist(),
            front_z=front_z,
        )

    im = Image.open(work_dir / orig_tex).convert("RGBA")
    fa = np.array(im)
    H, W = fa.shape[:2]
    uvs_np = np.array(uvs, dtype=np.float64)

    # Identify front-facing vertices of head (z near front_z and within front half)
    z_thresh = hmin[2] + (hmax[2] - hmin[2]) * 0.25
    x_center = float((hmin[0] + hmax[0]) * 0.5)
    head_w = float(hmax[0] - hmin[0])
    head_h = float(hmax[1] - hmin[1])

    feature_pts: List[np.ndarray] = []
    skin_samples: List[np.ndarray] = []

    for vis, tis in head_tris:
        if any(t < 0 for t in tis):
            continue
        tri_v = verts_np[vis]
        # Compute face normal to ensure it faces -Z (front)
        e1 = tri_v[1] - tri_v[0]
        e2 = tri_v[2] - tri_v[0]
        n = np.cross(e1, e2)
        n_norm = np.linalg.norm(n)
        if n_norm > 1e-8:
            n = n / n_norm
        if n[2] > -0.25:
            continue
        vc = tri_v.mean(0)
        if vc[2] > z_thresh:
            continue
        uvc = uvs_np[tis].mean(0)
        px = int(np.clip((uvc[0] % 1.0) * (W - 1), 0, W - 1))
        py = int(np.clip((1.0 - (uvc[1] % 1.0)) * (H - 1), 0, H - 1))
        r, g, b, a = fa[py, px]
        if a > 70:
            lum = (int(r) + int(g) + int(b)) / (3.0 * 255.0)
            kd_lum = sum(skin_rgb) / 3.0
            # Detect dark/drawn facial marks distinct from skin
            if lum < min(0.55, kd_lum * 0.72):
                feature_pts.append(vc)
            elif a > 200:
                skin_samples.append(np.array([r, g, b], dtype=np.float64) / 255.0)
        else:
            skin_samples.append(np.array(skin_rgb, dtype=np.float64))

    if len(feature_pts) < 6:
        # Reasonable anatomical fallback on front of Roblox head
        cy_eye = float(hmin[1] + head_h * 0.52)
        cy_mouth = float(hmin[1] + head_h * 0.27)
        eye_dx = head_w * 0.16
        ew = head_w * 0.16
        eh = head_h * 0.10
        mw = head_w * 0.24
        mh = head_h * 0.10
        return FaceLayout(
            found=True,
            skin_rgb=skin_rgb,
            head_min=hmin.tolist(),
            head_max=hmax.tolist(),
            front_z=front_z,
            left_eye=Region3D([x_center - eye_dx, cy_eye, front_z], [x_center - eye_dx - ew/2, cy_eye - eh/2, front_z], [x_center - eye_dx + ew/2, cy_eye + eh/2, front_z], ew, eh),
            right_eye=Region3D([x_center + eye_dx, cy_eye, front_z], [x_center + eye_dx - ew/2, cy_eye - eh/2, front_z], [x_center + eye_dx + ew/2, cy_eye + eh/2, front_z], ew, eh),
            mouth=Region3D([x_center, cy_mouth, front_z], [x_center - mw/2, cy_mouth - mh/2, front_z], [x_center + mw/2, cy_mouth + mh/2, front_z], mw, mh),
        )

    fpts = np.array(feature_pts, dtype=np.float64)
    # Split eyes (upper 55% of feature vertical span) vs mouth (lower)
    fy_min, fy_max = float(fpts[:, 1].min()), float(fpts[:, 1].max())
    ymid = fy_min + (fy_max - fy_min) * 0.45
    eyes = fpts[fpts[:, 1] >= ymid]
    mouth = fpts[fpts[:, 1] < ymid]

    def make_region(pts: np.ndarray, default_center: List[float], default_w: float, default_h: float) -> Region3D:
        if len(pts) < 2:
            c = default_center
            return Region3D(
                center=c,
                min_pt=[c[0] - default_w / 2, c[1] - default_h / 2, c[2]],
                max_pt=[c[0] + default_w / 2, c[1] + default_h / 2, c[2]],
                width=default_w,
                height=default_h,
            )
        mn = pts.min(0)
        mx = pts.max(0)
        c = ((mn + mx) * 0.5).tolist()
        w = max(float(mx[0] - mn[0]), default_w * 0.65)
        h = max(float(mx[1] - mn[1]), default_h * 0.65)
        return Region3D(center=c, min_pt=mn.tolist(), max_pt=mx.tolist(), width=w, height=h)

    reye_pts = eyes[eyes[:, 0] > x_center] if len(eyes) else np.empty((0, 3))
    leye_pts = eyes[eyes[:, 0] <= x_center] if len(eyes) else np.empty((0, 3))

    eye_default_w = head_w * 0.18
    eye_default_h = head_h * 0.11
    mouth_default_w = head_w * 0.24
    mouth_default_h = head_h * 0.11

    le = make_region(leye_pts, [x_center - head_w * 0.16, hmin[1] + head_h * 0.52, front_z], eye_default_w, eye_default_h)
    re = make_region(reye_pts, [x_center + head_w * 0.16, hmin[1] + head_h * 0.52, front_z], eye_default_w, eye_default_h)
    mo = make_region(mouth, [x_center, hmin[1] + head_h * 0.27, front_z], mouth_default_w, mouth_default_h)

    return FaceLayout(
        found=True,
        skin_rgb=skin_rgb,
        head_min=hmin.tolist(),
        head_max=hmax.tolist(),
        front_z=front_z,
        left_eye=le,
        right_eye=re,
        mouth=mo,
    )


def save_face_layout(layout: FaceLayout, out_path: Path) -> None:
    out_path.write_text(json.dumps(asdict(layout), indent=2), encoding="utf-8")
