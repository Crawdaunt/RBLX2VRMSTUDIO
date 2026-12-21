"""
Headless Blender 5.1 auto-rigging & facial blendshape generator for Roblox avatars.

Usage:
  blender --background --python blender_rig.py -- \
      --input avatar_clean.obj \
      --output avatar_rigged.glb \
      --meta rig_meta.json \
      --face-layout face_layout.json \
      --mat-info mat_info.json \
      --target-height 1.50 \
      --enable-face-rig 1 \
      --enable-spring-bones 1
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import bpy
import bmesh
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []
    p = argparse.ArgumentParser()
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--meta", required=True)
    p.add_argument("--face-layout", default="")
    p.add_argument("--mat-info", default="")
    p.add_argument("--target-height", type=float, default=1.50)
    p.add_argument("--enable-face-rig", type=int, default=1)
    p.add_argument("--enable-spring-bones", type=int, default=1)
    p.add_argument("--mouth-style", default="cat", choices=["cat", "standard"])
    return p.parse_args(argv)


def clear_scene() -> None:
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for block in (bpy.data.meshes, bpy.data.armatures, bpy.data.materials, bpy.data.images):
        for item in list(block):
            if item.users == 0:
                block.remove(item)


def import_model(filepath: Path) -> List[bpy.types.Object]:
    ext = filepath.suffix.lower()
    if ext == ".obj":
        bpy.ops.wm.obj_import(
            filepath=str(filepath),
            forward_axis="NEGATIVE_Z",
            up_axis="Y",
            use_split_objects=True,
            use_split_groups=True,
        )
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(filepath))
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(filepath))
    else:
        raise ValueError(f"Unsupported input format: {ext}")

    return [o for o in bpy.data.objects if o.type == "MESH"]


def world_bounds(objs: List[bpy.types.Object]) -> Tuple[Vector, Vector]:
    mn = Vector((1e9, 1e9, 1e9))
    mx = Vector((-1e9, -1e9, -1e9))
    for obj in objs:
        mat = obj.matrix_world
        for v in obj.data.vertices:
            p = mat @ v.co
            mn.x = min(mn.x, p.x)
            mn.y = min(mn.y, p.y)
            mn.z = min(mn.z, p.z)
            mx.x = max(mx.x, p.x)
            mx.y = max(mx.y, p.y)
            mx.z = max(mx.z, p.z)
    return mn, mx


def obj_world_bbox(obj: bpy.types.Object) -> Tuple[Vector, Vector, Vector]:
    mat = obj.matrix_world
    mn = Vector((1e9, 1e9, 1e9))
    mx = Vector((-1e9, -1e9, -1e9))
    for v in obj.data.vertices:
        p = mat @ v.co
        mn.x = min(mn.x, p.x)
        mn.y = min(mn.y, p.y)
        mn.z = min(mn.z, p.z)
        mx.x = max(mx.x, p.x)
        mx.y = max(mx.y, p.y)
        mx.z = max(mx.z, p.z)
    return mn, mx, (mn + mx) * 0.5


def fix_materials(mat_info: Dict[str, dict]) -> None:
    """Ensure clean Principled BSDF materials with proper alpha handling for glTF export."""
    for mat in bpy.data.materials:
        if not mat.use_nodes or not mat.node_tree:
            continue
        info = mat_info.get(mat.name, {})
        bsdf = None
        for n in mat.node_tree.nodes:
            if n.type == "BSDF_PRINCIPLED":
                bsdf = n
                break
        if bsdf is None:
            continue

        # Matte-friendly roughness for Roblox avatar look
        if "Roughness" in bsdf.inputs:
            bsdf.inputs["Roughness"].default_value = 0.78
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = 0.15

        # If opaque material, sever any accidental Alpha link
        blend_mode = info.get("blend_mode", "OPAQUE")
        if blend_mode == "OPAQUE":
            alpha_in = bsdf.inputs.get("Alpha")
            if alpha_in:
                for link in list(mat.node_tree.links):
                    if link.to_socket == alpha_in:
                        mat.node_tree.links.remove(link)
                alpha_in.default_value = 1.0
            mat.blend_method = "OPAQUE" if hasattr(mat, "blend_method") else mat.blend_method
        else:
            # Ensure Alpha comes from Base Color texture alpha if present
            mat.blend_method = "BLEND" if hasattr(mat, "blend_method") else mat.blend_method
            tex_node = None
            for n in mat.node_tree.nodes:
                if n.type == "TEX_IMAGE":
                    tex_node = n
                    break
            if tex_node and "Alpha" in tex_node.outputs and "Alpha" in bsdf.inputs:
                mat.node_tree.links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])


def apply_all_transforms(objs: List[bpy.types.Object]) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    if objs:
        bpy.context.view_layer.objects.active = objs[0]
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def classify_roblox_parts(mesh_objs: List[bpy.types.Object]) -> Dict[str, object]:
    """
    Classify split Roblox meshes into anatomical R15/R6 body parts and Handle accessories
    by spatial position & size (independent of Player number ordering).
    """
    player_objs: List[Tuple[bpy.types.Object, Vector, Vector, Vector]] = []
    handle_objs: List[Tuple[bpy.types.Object, Vector, Vector, Vector]] = []

    for o in mesh_objs:
        if len(o.data.vertices) == 0:
            continue
        mn, mx, c = obj_world_bbox(o)
        if re.match(r"^Player\d+", o.name, re.IGNORECASE):
            player_objs.append((o, mn, mx, c))
        else:
            handle_objs.append((o, mn, mx, c))

    result: Dict[str, object] = {
        "mode": "generic",
        "head": None,
        "hips_torso": None,
        "chest_torso": None,
        "left_arm": [],   # sorted top-to-bottom
        "right_arm": [],  # sorted top-to-bottom
        "left_leg": [],   # sorted top-to-bottom
        "right_leg": [],  # sorted top-to-bottom
        "handles": handle_objs,
        "all_players": player_objs,
    }

    if len(player_objs) < 5:
        return result

    result["mode"] = "roblox_split"

    # Torso parts are centered near x=0 in mid-height
    # Head is centered near x=0 and is the highest centered Player* part
    centered = [p for p in player_objs if abs(p[3].x) < 0.12]
    centered.sort(key=lambda p: p[3].z, reverse=True)

    if centered:
        result["head"] = centered[0][0]
        torso_candidates = centered[1:]
        if len(torso_candidates) >= 2:
            # Highest remaining centered -> UpperTorso (chest_torso), lower -> LowerTorso (hips_torso)
            result["chest_torso"] = torso_candidates[0][0]
            result["hips_torso"] = torso_candidates[-1][0]
        elif len(torso_candidates) == 1:
            result["chest_torso"] = torso_candidates[0][0]
            result["hips_torso"] = torso_candidates[0][0]

    # Estimate torso half-width and waist/hip height
    torso_ref = result["chest_torso"] or result["hips_torso"]
    hips_ref = result["hips_torso"] or result["chest_torso"]
    if torso_ref is not None:
        t_mn, t_mx, t_c = obj_world_bbox(torso_ref)
        torso_half_w = max((t_mx.x - t_mn.x) * 0.5, 0.15)
        waist_z = t_mn.z
    else:
        torso_half_w = 0.25
        waist_z = 0.72
    if hips_ref is not None:
        h_mn, _, _ = obj_world_bbox(hips_ref)
        hip_bottom_z = h_mn.z
    else:
        hip_bottom_z = waist_z - 0.10

    used = {result["head"], result["chest_torso"], result["hips_torso"]}
    limbs = [p for p in player_objs if p[0] not in used]

    # Arms sit laterally outside the torso width (|x| > torso_half_w * 0.92)
    # and above mid-thigh; Legs sit underneath the hips (|x| <= torso_half_w * 1.05).
    for p in limbs:
        obj, mn, mx, c = p
        if abs(c.x) > torso_half_w * 0.92 and c.z >= hip_bottom_z - 0.12:
            if c.x > 0:
                result["right_arm"].append(p)
            else:
                result["left_arm"].append(p)
        else:
            if c.x >= 0:
                result["right_leg"].append(p)
            else:
                result["left_leg"].append(p)

    for k in ("left_arm", "right_arm", "left_leg", "right_leg"):
        result[k].sort(key=lambda item: item[3].z, reverse=True)

    return result


def rotate_obj_around_pivot(obj: bpy.types.Object, pivot: Vector, rot_mat: Matrix) -> None:
    mesh = obj.data
    for v in mesh.vertices:
        rel = v.co - pivot
        v.co = pivot + (rot_mat @ rel)
    mesh.update()


def rig_head_features_nonlayered(
    head_obj: bpy.types.Object,
    face_layout: dict,
    mat_info: Dict[str, dict],
    input_dir: Path,
    mouth_style: str = "cat",
) -> List[str]:
    """
    Rig facial expressions & ':3' mouth transitions directly on a single flush layer
    with ZERO skin-cover patches and ZERO multi-depth polygon stacking:
      - Detects native 3D facial feature islands on Roblox Dynamic Heads (eyebrows,
        eyelashes, pupils, and ':3' mouth strokes) and deforms their vertices directly
        along the smooth skin surface BVH.
      - Adds a flush, same-material black line-art lower 'U' loop + short tongue-dimple
        crease tucked seamlessly inside the ':3' stroke at Basis (0.0), smoothly sliding
        downward along the head surface across 0.0 -> 1.0 to match the ':3' blep/open
        line-art reference with smooth intermediate transitions.
    """
    mesh = head_obj.data
    if len(mesh.vertices) == 0 or len(mesh.polygons) == 0:
        return []

    h_mn, h_mx, h_c = obj_world_bbox(head_obj)
    head_w = max(h_mx.x - h_mn.x, 0.18)
    head_h = max(h_mx.z - h_mn.z, 0.18)

    # Load original face RGBA texture (if present) to classify dark stroke islands vs skin
    head_mat_idx = 0
    head_mat_name = head_obj.material_slots[0].material.name if head_obj.material_slots and head_obj.material_slots[0].material else ""
    orig_tex_name = mat_info.get(head_mat_name, {}).get("orig_tex_file")
    img_px = None
    img_w, img_h = 0, 0
    if orig_tex_name and (input_dir / orig_tex_name).is_file():
        b_img = bpy.data.images.load(str(input_dir / orig_tex_name))
        img_w, img_h = b_img.size
        img_px = list(b_img.pixels)  # flat RGBA floats, bottom-to-top (matches UV v)
        bpy.data.images.remove(b_img)

    uv_layer = mesh.uv_layers.active.data if mesh.uv_layers.active else None

    def sample_poly_rgba(poly) -> Tuple[float, float, float, float]:
        if img_px is None or uv_layer is None or img_w == 0 or img_h == 0:
            return (1.0, 1.0, 1.0, 0.0)
        u_sum, v_sum = 0.0, 0.0
        for li in poly.loop_indices:
            uv = uv_layer[li].uv
            u_sum += uv.x
            v_sum += uv.y
        n = max(1, len(poly.loop_indices))
        u = (u_sum / n) % 1.0
        v = (v_sum / n) % 1.0
        ix = max(0, min(img_w - 1, int(u * (img_w - 1))))
        iy = max(0, min(img_h - 1, int(v * (img_h - 1))))
        base = (iy * img_w + ix) * 4
        return (img_px[base], img_px[base + 1], img_px[base + 2], img_px[base + 3])

    # Build vertex adjacency & connected mesh islands
    adj: Dict[int, List[int]] = {v.index: [] for v in mesh.vertices}
    v_polys: Dict[int, List[int]] = {v.index: [] for v in mesh.vertices}
    poly_rgba: List[Tuple[float, float, float, float]] = []

    for p in mesh.polygons:
        poly_rgba.append(sample_poly_rgba(p))
        pvs = list(p.vertices)
        for vi in pvs:
            v_polys[vi].append(p.index)
        for i in range(len(pvs)):
            u_v = pvs[i]
            w_v = pvs[(i + 1) % len(pvs)]
            adj[u_v].append(w_v)
            adj[w_v].append(u_v)

    visited = set()
    islands: List[dict] = []
    for v in mesh.vertices:
        if v.index in visited:
            continue
        comp = []
        queue = [v.index]
        visited.add(v.index)
        while queue:
            curr = queue.pop()
            comp.append(curr)
            for nb in adj[curr]:
                if nb not in visited:
                    visited.add(nb)
                    queue.append(nb)
        p_indices = list({pi for vi in comp for pi in v_polys[vi]})
        if p_indices:
            r_m = sum(poly_rgba[pi][0] for pi in p_indices) / len(p_indices)
            g_m = sum(poly_rgba[pi][1] for pi in p_indices) / len(p_indices)
            b_m = sum(poly_rgba[pi][2] for pi in p_indices) / len(p_indices)
            a_m = sum(poly_rgba[pi][3] for pi in p_indices) / len(p_indices)
        else:
            r_m, g_m, b_m, a_m = 1.0, 1.0, 1.0, 0.0
        pts = [mesh.vertices[vi].co for vi in comp]
        mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
        mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
        islands.append({
            "verts": comp,
            "polys": p_indices,
            "rgba": (r_m, g_m, b_m, a_m),
            "lum": (r_m + g_m + b_m) / 3.0,
            "mn": mn,
            "mx": mx,
            "center": (mn + mx) * 0.5,
        })

    # Identify smooth skin islands vs dark facial stroke islands
    dark_islands = [
        isl for isl in islands
        if isl["rgba"][3] > 0.35 and isl["lum"] < 0.42 and isl["center"].y > h_c.y - head_w * 0.05 and len(isl["verts"]) < 300
    ]
    dark_poly_set = {pi for isl in dark_islands for pi in isl["polys"]}

    # Build BVHTree exclusively from smooth skin polygons so surface snapping has zero bumps!
    skin_verts_co = [v.co.copy() for v in mesh.vertices]
    skin_polys = [tuple(p.vertices) for p in mesh.polygons if p.index not in dark_poly_set]
    if not skin_polys:
        skin_polys = [tuple(p.vertices) for p in mesh.polygons]
    skin_bvh = BVHTree.FromPolygons(skin_verts_co, skin_polys)

    def snap_to_skin(x: float, z: float, clearance: float) -> Vector:
        origin = Vector((x, h_mx.y + 0.4, z))
        direction = Vector((0.0, -1.0, 0.0))
        loc, norm, _, _ = skin_bvh.ray_cast(origin, direction)
        if loc is not None:
            return Vector((x, loc.y + clearance, z))
        return Vector((x, h_mx.y + clearance, z))

    def skin_y_at(x: float, z: float) -> float:
        origin = Vector((x, h_mx.y + 0.4, z))
        loc, _, _, _ = skin_bvh.ray_cast(origin, Vector((0.0, -1.0, 0.0)))
        return loc.y if loc is not None else h_mx.y

    # Record per-vertex baseline clearance over smooth skin so native strokes never change depth!
    base_co = {v.index: v.co.copy() for v in mesh.vertices}
    base_clearance = {
        v.index: max(0.0006, v.co.y - skin_y_at(v.co.x, v.co.z))
        for v in mesh.vertices
    }

    # Find a pure-black UV coordinate from existing dark islands (so new mouth-loop quads share Player1Mtl with 0 new materials!)
    dark_uv = Vector((0.312, 0.450))
    use_existing_mat = False
    if dark_islands and uv_layer is not None:
        sample_pi = dark_islands[0]["polys"][0]
        li0 = mesh.polygons[sample_pi].loop_indices[0]
        dark_uv = uv_layer[li0].uv.copy()
        head_mat_idx = mesh.polygons[sample_pi].material_index
        use_existing_mat = True

    # Classify dark islands into Mouth, Left/Right Eyes, Left/Right Brows
    mouth_verts: List[int] = []
    left_eye_verts: List[int] = []
    right_eye_verts: List[int] = []
    left_brow_verts: List[int] = []
    right_brow_verts: List[int] = []

    if len(dark_islands) >= 3:
        z_all_min = min(isl["mn"].z for isl in dark_islands)
        z_all_max = max(isl["mx"].z for isl in dark_islands)
        z_split = z_all_min + (z_all_max - z_all_min) * 0.42

        upper_left = []
        upper_right = []
        for isl in dark_islands:
            if isl["center"].z < z_split:
                mouth_verts.extend(isl["verts"])
            else:
                # Note: In Blender -X is character's Left, +X is character's Right
                if isl["center"].x < h_c.x:
                    upper_left.append(isl)
                else:
                    upper_right.append(isl)

        def split_eye_and_brow(side_islands: List[dict]) -> Tuple[List[int], List[int]]:
            if not side_islands:
                return [], []
            # Main eye has largest X span; brow sits higher and narrower
            max_w = max(isl["mx"].x - isl["mn"].x for isl in side_islands)
            main_z = max(isl["center"].z for isl in side_islands if (isl["mx"].x - isl["mn"].x) >= max_w * 0.75)
            e_v, b_v = [], []
            for isl in side_islands:
                w = isl["mx"].x - isl["mn"].x
                if isl["mn"].z > main_z - 0.002 and w < max_w * 0.65:
                    b_v.extend(isl["verts"])
                else:
                    e_v.extend(isl["verts"])
            return e_v, b_v

        left_eye_verts, left_brow_verts = split_eye_and_brow(upper_left)
        right_eye_verts, right_brow_verts = split_eye_and_brow(upper_right)

    # Measure native ':3' mouth centerline, tilt frame, and stroke width
    if mouth_verts:
        m_pts = [base_co[vi] for vi in mouth_verts]
        m_xmin = min(p.x for p in m_pts)
        m_xmax = max(p.x for p in m_pts)
        m_zmin = min(p.z for p in m_pts)
        m_zmax = max(p.z for p in m_pts)
        mouth_span = max(m_xmax - m_xmin, 0.03)
        mouth_center = Vector(((m_xmin + m_xmax) * 0.5, max(p.y for p in m_pts), (m_zmin + m_zmax) * 0.5))

        # Sample 25 bins from -X (viewer right) to +X (viewer left) along the native ':3' curve
        n_bins = 25
        curve_samples: List[Vector] = []
        thicknesses: List[float] = []
        clearances: List[float] = []
        for b_i in range(n_bins):
            x0 = m_xmin + (b_i / n_bins) * mouth_span
            x1 = m_xmin + ((b_i + 1) / n_bins) * mouth_span
            sub = [vi for vi in mouth_verts if x0 - 0.002 <= base_co[vi].x <= x1 + 0.002]
            if sub:
                zs = [base_co[vi].z for vi in sub]
                xs = [base_co[vi].x for vi in sub]
                cx_b = sum(xs) / len(xs)
                # Use lower-middle of stroke in outer hooks so centerline follows main ':3' body cleanly
                z_lo, z_hi = min(zs), max(zs)
                cz_b = (z_lo + z_hi) * 0.5
                th = z_hi - z_lo
                if 0.15 < (b_i / n_bins) < 0.85 and th > 0.001:
                    thicknesses.append(th)
                clearances.append(sum(base_clearance[vi] for vi in sub) / len(sub))
                curve_samples.append(Vector((cx_b, 0.0, cz_b)))

        stroke_w = sorted(thicknesses)[len(thicknesses) // 2] if thicknesses else max(mouth_span * 0.065, 0.0048)
        stroke_w = max(0.0038, min(stroke_w, 0.0075))
        surf_off = max(0.0011, (sum(clearances) / len(clearances)) if clearances else 0.0014)

        # Find left bowl (-X half), center ':3' peak, and right bowl (+X half)
        mid_idx = len(curve_samples) // 2
        left_half = curve_samples[2 : max(4, mid_idx)]
        right_half = curve_samples[min(len(curve_samples) - 3, mid_idx) : max(mid_idx + 1, len(curve_samples) - 2)]
        bowl_neg = min(left_half, key=lambda p: p.z) if left_half else Vector((m_xmin + mouth_span * 0.24, 0.0, mouth_center.z))
        bowl_pos = min(right_half, key=lambda p: p.z) if right_half else Vector((m_xmin + mouth_span * 0.78, 0.0, mouth_center.z))

        # Ensure bowl_neg.x < bowl_pos.x
        if bowl_neg.x > bowl_pos.x:
            bowl_neg, bowl_pos = bowl_pos, bowl_neg

        # Center ':3' peak is maximum Z between the two bowls
        between = [p for p in curve_samples if bowl_neg.x <= p.x <= bowl_pos.x]
        peak_pt = max(between, key=lambda p: p.z) if between else Vector(((bowl_neg.x + bowl_pos.x) * 0.5, 0.0, mouth_center.z + stroke_w * 0.5))
    else:
        # Fallback if a head has no detached 3D mouth island
        mouth_center = Vector((h_c.x, h_mx.y, h_mn.z + head_h * 0.28))
        mouth_span = head_w * 0.30
        stroke_w = 0.0050
        surf_off = 0.0012
        bowl_neg = Vector((mouth_center.x - mouth_span * 0.28, 0.0, mouth_center.z))
        bowl_pos = Vector((mouth_center.x + mouth_span * 0.28, 0.0, mouth_center.z))
        peak_pt = Vector((mouth_center.x, 0.0, mouth_center.z + stroke_w * 0.9))
        curve_samples = [
            Vector((mouth_center.x + (k / 24.0 - 0.5) * mouth_span, 0.0, mouth_center.z))
            for k in range(25)
        ]

    # Orthonormal 2D smirk frame in (X, Z) plane:
    # T points from bowl_neg (-X) toward bowl_pos (+X); D points perpendicular DOWNWARD
    dx_b = bowl_pos.x - bowl_neg.x
    dz_b = bowl_pos.z - bowl_neg.z
    b_len = math.hypot(dx_b, dz_b)
    if b_len > 1e-5:
        tx, tz = dx_b / b_len, dz_b / b_len
    else:
        tx, tz = 1.0, 0.0
    # Downward perpendicular in (X, Z): rotate T by -90 deg -> (tz, -tx) has negative Z since tx > 0
    dnx, dnz = tz, -tx

    def interp_curve_xz(x_query: float) -> float:
        if not curve_samples:
            return mouth_center.z
        if x_query <= curve_samples[0].x:
            return curve_samples[0].z
        if x_query >= curve_samples[-1].x:
            return curve_samples[-1].z
        for i in range(len(curve_samples) - 1):
            p0, p1 = curve_samples[i], curve_samples[i + 1]
            if p0.x <= x_query <= p1.x:
                span = max(1e-6, p1.x - p0.x)
                t = (x_query - p0.x) / span
                return p0.z * (1.0 - t) + p1.z * t
        return mouth_center.z

    # If no existing black UV available, create 1 single unlit-black ink material (still 0 skin patches!)
    if not use_existing_mat:
        mat_ink = bpy.data.materials.new(name="FaceInk")
        mat_ink.use_nodes = True
        for n in mat_ink.node_tree.nodes:
            if n.type == "BSDF_PRINCIPLED":
                n.inputs["Base Color"].default_value = (0.01, 0.01, 0.012, 1.0)
                if "Roughness" in n.inputs:
                    n.inputs["Roughness"].default_value = 0.95
        head_obj.data.materials.append(mat_ink)
        head_mat_idx = len(head_obj.data.materials) - 1

    # Add flush single-layer Lower 'U'-Loop Ribbon (36 segs) + Short Tongue-Dimple Crease (10 segs)
    # directly into head_obj's BMesh, tucked cleanly inside the ':3' stroke at Basis (0.00)!
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.ensure_lookup_table()
    uv_lay_bm = bm.loops.layers.uv.active or bm.loops.layers.uv.new("UVMap")

    n_loop = 36
    n_dimple = 10

    # Anchor positions right under the two ':3' bowls so the outer ':3' hooks flare cleanly outside the U-loop (matching reference image!)
    anchor_neg_x = bowl_neg.x + b_len * 0.02
    anchor_pos_x = bowl_pos.x - b_len * 0.02

    def build_ribbon_in_bm(n_segs: int, init_centers: List[Tuple[float, float]], init_normals: List[Tuple[float, float]], half_w: float) -> List[Tuple[int, int]]:
        rows: List[Tuple[bmesh.types.BMVert, bmesh.types.BMVert]] = []
        for (cx_r, cz_r), (nx_r, nz_r) in zip(init_centers, init_normals):
            p_in = snap_to_skin(cx_r - nx_r * half_w, cz_r - nz_r * half_w, surf_off)
            p_out = snap_to_skin(cx_r + nx_r * half_w, cz_r + nz_r * half_w, surf_off)
            v0 = bm.verts.new(p_in)
            v1 = bm.verts.new(p_out)
            rows.append((v0, v1))
        for i in range(n_segs):
            a0, a1 = rows[i]
            b0, b1 = rows[i + 1]
            # Check winding so normal faces +Y (front)
            e1 = b0.co - a0.co
            e2 = a1.co - a0.co
            cross_y = e1.z * e2.x - e1.x * e2.z
            if cross_y >= 0:
                f = bm.faces.new((a0, b0, b1, a1))
            else:
                f = bm.faces.new((a0, a1, b1, b0))
            f.material_index = head_mat_idx
            for loop in f.loops:
                loop[uv_lay_bm].uv = dark_uv
        bm.verts.index_update()
        return [(v0.index, v1.index) for v0, v1 in rows]

    # Basis centers for Lower U-Loop: tucked smoothly along the native ':3' centerline!
    loop_basis_c = []
    loop_basis_n = []
    for i in range(n_loop + 1):
        s = i / n_loop
        xq = anchor_neg_x * (1.0 - s) + anchor_pos_x * s
        zq = interp_curve_xz(xq)
        loop_basis_c.append((xq, zq))
        loop_basis_n.append((dnx, dnz))

    loop_pairs = build_ribbon_in_bm(n_loop, loop_basis_c, loop_basis_n, stroke_w * 0.24)

    # Basis centers for Short Center Dimple Crease: tucked cleanly inside the ':3' center peak!
    dimple_basis_c = []
    dimple_basis_n = []
    for i in range(n_dimple + 1):
        u_off = (i / n_dimple - 0.5) * stroke_w * 0.35
        xq = peak_pt.x + tx * u_off
        zq = interp_curve_xz(xq)
        dimple_basis_c.append((xq, zq))
        dimple_basis_n.append((dnx, dnz))

    dimple_pairs = build_ribbon_in_bm(n_dimple, dimple_basis_c, dimple_basis_n, stroke_w * 0.18)

    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    # Refresh baseline vertex coordinates after adding ribbons
    all_base_co = [v.co.copy() for v in mesh.vertices]
    ribbon_and_feature_verts = (
        set(mouth_verts)
        | set(left_eye_verts)
        | set(right_eye_verts)
        | set(left_brow_verts)
        | set(right_brow_verts)
        | {vi for pair in (loop_pairs + dimple_pairs) for vi in pair}
    )

    # Create Basis Shape Key on head_obj
    if not mesh.shape_keys:
        head_obj.shape_key_add(name="Basis", from_mix=False)

    # --- Deformation Helpers ---
    def transform_mouth_pt(x_orig: float, z_orig: float, width_scale: float, arch_boost: float, corner_lift: float, v_shift: float, frown_flip: float, flatten_cat_dip: float = 0.0) -> Tuple[float, float]:
        rel_x = x_orig - mouth_center.x
        rel_z = z_orig - mouth_center.z
        # Project onto smirk basis (T, -D) where U_up = -D = (-dnx, -dnz)
        u_t = rel_x * tx + rel_z * tz
        v_up = rel_x * (-dnx) + rel_z * (-dnz)

        half_span = max(mouth_span * 0.5, 0.015)
        u_norm = max(-1.25, min(1.25, u_t / half_span))
        au = min(1.0, abs(u_norm))

        u_new = u_t * width_scale
        dv = v_shift * mouth_span

        # Boost or flatten the ':3' twin arches
        dv += arch_boost * (math.sin(au * math.pi) ** 1.3) * stroke_w * 0.85
        dv += corner_lift * (au ** 2.0) * mouth_span * 0.14

        if flatten_cat_dip > 0.0:
            # For standard oval mode: lift bowls & round into an upper arch
            dv += flatten_cat_dip * (1.0 - au ** 2) * mouth_span * 0.18

        if frown_flip > 0.0:
            # Smoothly bend outer ':3' curls downward into a soft rounded cat frown
            dv -= frown_flip * (au ** 1.35) * mouth_span * 0.19
            dv += frown_flip * (1.0 - au ** 2) * mouth_span * 0.03

        v_new = v_up + dv
        x_new = mouth_center.x + u_new * tx + v_new * (-dnx)
        z_new = mouth_center.z + u_new * tz + v_new * (-dnz)
        return x_new, z_new

    def apply_mouth_morph(
        sk,
        width_scale: float = 1.0,
        arch_boost: float = 0.0,
        corner_lift: float = 0.0,
        v_shift: float = 0.0,
        frown_flip: float = 0.0,
        loop_drop: float = 0.0,
        loop_roundness: float = 0.82,
        dimple_ratio: float = 0.36,
        chin_drop: float = 0.0,
    ) -> None:
        flatten_dip = 0.85 if (mouth_style == "standard" and loop_drop > 0.1) else 0.0

        # 1) Deform native ':3' upper mouth stroke vertices directly along skin surface
        for vi in mouth_verts:
            p0 = all_base_co[vi]
            xn, zn = transform_mouth_pt(p0.x, p0.z, width_scale, arch_boost, corner_lift, v_shift, frown_flip, flatten_dip)
            sk.data[vi].co = snap_to_skin(xn, zn, base_clearance.get(vi, surf_off))

        # 2) Deform flush single-layer Lower 'U'-Loop + Tongue-Dimple Crease
        if loop_drop <= 0.001:
            # Closed mouth: transform ribbons identically to ':3' stroke so they stay 100% tucked inside it!
            for idx_a, idx_b in loop_pairs + dimple_pairs:
                for vi in (idx_a, idx_b):
                    p0 = all_base_co[vi]
                    xn, zn = transform_mouth_pt(p0.x, p0.z, width_scale, arch_boost, corner_lift, v_shift, frown_flip, flatten_dip)
                    sk.data[vi].co = snap_to_skin(xn, zn, surf_off)
        else:
            # Open ':3' mouth (reference image style!): smooth rounded 'U' loop dropping perpendicular to ':3' smirk
            ax0, az0 = transform_mouth_pt(anchor_neg_x, interp_curve_xz(anchor_neg_x), width_scale, arch_boost, corner_lift, v_shift, frown_flip, flatten_dip)
            ax1, az1 = transform_mouth_pt(anchor_pos_x, interp_curve_xz(anchor_pos_x), width_scale, arch_boost, corner_lift, v_shift, frown_flip, flatten_dip)

            mid_ax = (ax0 + ax1) * 0.5
            mid_az = (az0 + az1) * 0.5
            half_ux = (ax1 - ax0) * 0.5
            half_uz = (az1 - az0) * 0.5
            drop_m = loop_drop * b_len * 0.92

            centers_u: List[Tuple[float, float]] = []
            for i in range(n_loop + 1):
                s = i / n_loop
                theta = s * math.pi  # 0 -> pi
                # Rounded U-curve: leaves bowls nearly vertically and rounds cleanly at bottom
                cos_t = -math.cos(theta)  # -1 .. +1
                u_bulge = math.copysign(abs(cos_t) ** 0.88, cos_t)
                d_amt = (math.sin(theta) ** loop_roundness) * drop_m
                cx_i = mid_ax + half_ux * u_bulge + dnx * d_amt
                cz_i = mid_az + half_uz * u_bulge + dnz * d_amt
                centers_u.append((cx_i, cz_i))

            for i, (idx_in, idx_out) in enumerate(loop_pairs):
                prev_c = centers_u[max(0, i - 1)]
                next_c = centers_u[min(n_loop, i + 1)]
                seg_dx = next_c[0] - prev_c[0]
                seg_dz = next_c[1] - prev_c[1]
                seg_l = math.hypot(seg_dx, seg_dz)
                if seg_l > 1e-6:
                    # Outward normal of the U curve
                    nx_i = seg_dz / seg_l
                    nz_i = -seg_dx / seg_l
                else:
                    nx_i, nz_i = dnx, dnz
                s = i / n_loop
                end_taper = 0.72 + 0.28 * math.sin(s * math.pi)
                hw = stroke_w * 0.48 * end_taper
                # Extra convex-chin chord clearance at bottom of U so 0.25/0.50/0.75 linear morphs never clip the cheek
                mid_chord_clear = surf_off + 0.0028 * math.sin(s * math.pi) * loop_drop
                cx_i, cz_i = centers_u[i]
                sk.data[idx_in].co = snap_to_skin(cx_i - nx_i * hw, cz_i - nz_i * hw, mid_chord_clear)
                sk.data[idx_out].co = snap_to_skin(cx_i + nx_i * hw, cz_i + nz_i * hw, mid_chord_clear)

            # Short Center Tongue-Dimple Crease extending down from ':3' center peak (like reference image!)
            px_top, pz_top = transform_mouth_pt(peak_pt.x, peak_pt.z, width_scale, arch_boost, corner_lift, v_shift, frown_flip, flatten_dip)
            crease_len = drop_m * (dimple_ratio if mouth_style == "cat" else 0.0)
            for i, (idx_in, idx_out) in enumerate(dimple_pairs):
                s = i / n_dimple
                cx_i = px_top + dnx * (s * crease_len)
                cz_i = pz_top + dnz * (s * crease_len)
                # Normal perpendicular to D is T = (tx, tz)
                taper = (1.0 - 0.55 * s) if crease_len > 1e-4 else 0.35
                hw = stroke_w * 0.38 * taper
                dimple_clear = surf_off + 0.0020 * s * loop_drop
                sk.data[idx_in].co = snap_to_skin(cx_i - tx * hw, cz_i - tz * hw, dimple_clear)
                sk.data[idx_out].co = snap_to_skin(cx_i + tx * hw, cz_i + tz * hw, dimple_clear)

        # 3) Subtle lower-chin vertex follow on smooth skin (never overwriting mouth or ribbon vertices!)
        if abs(chin_drop) > 1e-5:
            dz_chin = -head_h * 0.022 * chin_drop
            for vi in range(len(mesh.vertices)):
                if vi in ribbon_and_feature_verts:
                    continue
                p0 = all_base_co[vi]
                if p0.y > h_c.y and p0.z < h_mn.z + head_h * 0.24:
                    wz = max(0.0, 1.0 - (p0.z - h_mn.z) / (head_h * 0.24))
                    wx = max(0.0, 1.0 - abs(p0.x - h_c.x) / (head_w * 0.45))
                    wy = max(0.0, (p0.y - h_c.y) / max(0.04, h_mx.y - h_c.y))
                    w = (wz ** 1.6) * wx * wy
                    if w > 1e-4:
                        sk.data[vi].co = Vector((p0.x, p0.y, p0.z + dz_chin * w))

    def apply_eye_morph(sk, eye_v_list: List[int], close_amt: float = 1.0, happy_arc: float = 0.0, outer_droop: float = 0.0, is_left: bool = True) -> None:
        if not eye_v_list:
            return
        pts = [all_base_co[vi] for vi in eye_v_list]
        ex_min, ex_max = min(p.x for p in pts), max(p.x for p in pts)
        ez_min, ez_max = min(p.z for p in pts), max(p.z for p in pts)
        ex_c = (ex_min + ex_max) * 0.5
        ew = max(ex_max - ex_min, 0.02)
        eh = max(ez_max - ez_min, 0.01)
        target_base_z = ez_min + eh * (0.58 if happy_arc > 0 else 0.32)

        for vi in eye_v_list:
            p0 = all_base_co[vi]
            u = max(-1.0, min(1.0, ((p0.x - ex_c) / (ew * 0.5))))
            # Squash vertical thickness smoothly toward closed lash line
            keep_h = 1.0 - 0.80 * close_amt
            z_squashed = target_base_z + (p0.z - target_base_z) * keep_h
            z_target = p0.z * (1.0 - close_amt) + z_squashed * close_amt
            # Add happy '^' arch or sad outer droop
            z_target += happy_arc * (1.0 - u * u) * eh * 0.52
            outer_dir = -u if is_left else u  # -X is left outer, +X is right outer
            if outer_droop != 0.0:
                z_target += outer_droop * max(0.0, outer_dir) * eh * 0.35
            sk.data[vi].co = snap_to_skin(p0.x, z_target, base_clearance.get(vi, surf_off))

    def apply_brow_morph(sk, brow_v_list: List[int], lift: float = 0.0, slant_in: float = 0.0, is_left: bool = True) -> None:
        if not brow_v_list:
            return
        pts = [all_base_co[vi] for vi in brow_v_list]
        bx_min, bx_max = min(p.x for p in pts), max(p.x for p in pts)
        bx_c = (bx_min + bx_max) * 0.5
        bw = max(bx_max - bx_min, 0.015)
        for vi in brow_v_list:
            p0 = all_base_co[vi]
            u = max(-1.0, min(1.0, (p0.x - bx_c) / (bw * 0.5)))
            # Inner direction toward nose (x=0): +u for left (-X), -u for right (+X)
            inner_u = u if is_left else -u
            dz = lift * head_h * 0.025 - slant_in * inner_u * head_h * 0.028
            sk.data[vi].co = snap_to_skin(p0.x, p0.z + dz, base_clearance.get(vi, surf_off))

    morph_names: List[str] = []

    # 1) Blink, Blink_L, Blink_R (smooth 0..1 native 3D eye squash, zero skin patch!)
    sk_blink = head_obj.shape_key_add(name="Blink", from_mix=False)
    apply_eye_morph(sk_blink, left_eye_verts, close_amt=1.0, is_left=True)
    apply_eye_morph(sk_blink, right_eye_verts, close_amt=1.0, is_left=False)
    morph_names.append("Blink")

    sk_blink_l = head_obj.shape_key_add(name="Blink_L", from_mix=False)
    apply_eye_morph(sk_blink_l, left_eye_verts, close_amt=1.0, is_left=True)
    morph_names.append("Blink_L")

    sk_blink_r = head_obj.shape_key_add(name="Blink_R", from_mix=False)
    apply_eye_morph(sk_blink_r, right_eye_verts, close_amt=1.0, is_left=False)
    morph_names.append("Blink_R")

    # 2) ':3' Line-Art Vowel Transitions (A, I, U, E, O) matching reference image!
    # A: Full ':3' + rounded lower 'U' loop + subtle center tongue crease (1:1 reference image!)
    sk_a = head_obj.shape_key_add(name="A", from_mix=False)
    apply_mouth_morph(sk_a, width_scale=1.03, arch_boost=0.22, corner_lift=0.10, v_shift=0.02, loop_drop=0.95, loop_roundness=0.80, dimple_ratio=0.38, chin_drop=0.9)
    morph_names.append("A")

    # I: Wide stretched smug ':3' grin
    sk_i = head_obj.shape_key_add(name="I", from_mix=False)
    apply_mouth_morph(sk_i, width_scale=1.18, arch_boost=0.18, corner_lift=0.32, v_shift=0.01, loop_drop=0.0)
    morph_names.append("I")

    # U: Tight pinched ':3' (omega) cat pout
    sk_u = head_obj.shape_key_add(name="U", from_mix=False)
    apply_mouth_morph(sk_u, width_scale=0.72, arch_boost=0.55, corner_lift=0.12, v_shift=0.0, loop_drop=0.0)
    morph_names.append("U")

    # E: Half-open ':3' talking frame (smooth midpoint between Neutral and A!)
    sk_e = head_obj.shape_key_add(name="E", from_mix=False)
    apply_mouth_morph(sk_e, width_scale=1.09, arch_boost=0.20, corner_lift=0.20, v_shift=0.015, loop_drop=0.52, loop_roundness=0.84, dimple_ratio=0.26, chin_drop=0.45)
    morph_names.append("E")

    # O: Compact rounded cat ':o' loop under narrowed ':3'
    sk_o = head_obj.shape_key_add(name="O", from_mix=False)
    apply_mouth_morph(sk_o, width_scale=0.76, arch_boost=0.15, corner_lift=-0.05, v_shift=0.01, loop_drop=0.80, loop_roundness=0.75, dimple_ratio=0.25, chin_drop=0.75)
    morph_names.append("O")

    # 3) Emotions (Joy, Fun, Angry, Sorrow)
    sk_joy = head_obj.shape_key_add(name="Joy", from_mix=False)
    apply_eye_morph(sk_joy, left_eye_verts, close_amt=1.0, happy_arc=1.0, is_left=True)
    apply_eye_morph(sk_joy, right_eye_verts, close_amt=1.0, happy_arc=1.0, is_left=False)
    apply_brow_morph(sk_joy, left_brow_verts, lift=0.8, is_left=True)
    apply_brow_morph(sk_joy, right_brow_verts, lift=0.8, is_left=False)
    apply_mouth_morph(sk_joy, width_scale=1.12, arch_boost=0.35, corner_lift=0.35, v_shift=0.025, loop_drop=0.85, loop_roundness=0.82, dimple_ratio=0.36, chin_drop=0.4)
    morph_names.append("Joy")

    sk_fun = head_obj.shape_key_add(name="Fun", from_mix=False)
    apply_brow_morph(sk_fun, left_brow_verts, lift=0.35, is_left=True)
    apply_brow_morph(sk_fun, right_brow_verts, lift=0.75, is_left=False)
    apply_mouth_morph(sk_fun, width_scale=1.08, arch_boost=0.40, corner_lift=0.30, v_shift=0.015, loop_drop=0.58, loop_roundness=0.80, dimple_ratio=0.42)
    morph_names.append("Fun")

    sk_angry = head_obj.shape_key_add(name="Angry", from_mix=False)
    apply_eye_morph(sk_angry, left_eye_verts, close_amt=0.25, is_left=True)
    apply_eye_morph(sk_angry, right_eye_verts, close_amt=0.25, is_left=False)
    apply_brow_morph(sk_angry, left_brow_verts, lift=-0.65, slant_in=1.15, is_left=True)
    apply_brow_morph(sk_angry, right_brow_verts, lift=-0.65, slant_in=1.15, is_left=False)
    apply_mouth_morph(sk_angry, width_scale=0.95, arch_boost=-0.20, corner_lift=-0.10, v_shift=-0.01, frown_flip=0.62, loop_drop=0.0)
    morph_names.append("Angry")

    sk_sorrow = head_obj.shape_key_add(name="Sorrow", from_mix=False)
    apply_eye_morph(sk_sorrow, left_eye_verts, close_amt=0.22, outer_droop=-1.0, is_left=True)
    apply_eye_morph(sk_sorrow, right_eye_verts, close_amt=0.22, outer_droop=-1.0, is_left=False)
    apply_brow_morph(sk_sorrow, left_brow_verts, lift=0.25, slant_in=-1.10, is_left=True)
    apply_brow_morph(sk_sorrow, right_brow_verts, lift=0.25, slant_in=-1.10, is_left=False)
    apply_mouth_morph(sk_sorrow, width_scale=0.86, arch_boost=-0.10, corner_lift=-0.08, v_shift=-0.015, frown_flip=0.55, loop_drop=0.0)
    morph_names.append("Sorrow")

    return morph_names


def add_subtle_head_jaw_morphs(head_obj: bpy.types.Object, face_layout: dict, scale_factor: float) -> None:
    """Add matching subtle chin drop on A/O/Joy so the head geometry moves gently with lip-sync."""
    if not head_obj or not face_layout or not face_layout.get("found"):
        return
    h_mn, h_mx, h_c = obj_world_bbox(head_obj)
    head_h = h_mx.z - h_mn.z
    head_w = h_mx.x - h_mn.x

    if not head_obj.data.shape_keys:
        head_obj.shape_key_add(name="Basis", from_mix=False)

    def add_chin_drop(name: str, dz: float, dx_scale: float = 0.0) -> None:
        sk = head_obj.shape_key_add(name=name, from_mix=False)
        for i, v in enumerate(head_obj.data.vertices):
            p = v.co
            # Only affect lower front chin region smoothly
            if p.y > h_c.y and p.z < h_mn.z + head_h * 0.34:
                w_z = max(0.0, 1.0 - (p.z - h_mn.z) / (head_h * 0.34))
                w_x = max(0.0, 1.0 - abs(p.x - h_c.x) / (head_w * 0.48))
                w_y = max(0.0, (p.y - h_c.y) / max(0.05, h_mx.y - h_c.y))
                w = (w_z ** 1.5) * w_x * w_y
                sk.data[i].co = Vector((p.x + (p.x - h_c.x) * dx_scale * w, p.y, p.z + dz * w))

    drop = head_h * 0.035
    add_chin_drop("A", -drop)
    add_chin_drop("O", -drop * 0.85, -0.04)
    add_chin_drop("E", -drop * 0.45, 0.03)
    add_chin_drop("Joy", -drop * 0.35, 0.04)


def assign_vertex_group(obj: bpy.types.Object, bone_name: str, weights: Optional[Dict[int, float]] = None) -> None:
    vg = obj.vertex_groups.get(bone_name)
    if vg is None:
        vg = obj.vertex_groups.new(name=bone_name)
    if weights is None:
        all_idx = [v.index for v in obj.data.vertices]
        if all_idx:
            vg.add(all_idx, 1.0, "REPLACE")
    else:
        for vid, w in weights.items():
            if w > 1e-4:
                vg.add([vid], min(1.0, max(0.0, w)), "ADD")


def normalize_obj_weights(obj: bpy.types.Object) -> None:
    """Normalize all vertex weights on an object so every vertex sums to 1.0."""
    vgs = obj.vertex_groups
    if not vgs:
        return
    for v in obj.data.vertices:
        total = sum(g.weight for g in v.groups)
        if total > 1e-6:
            for g in v.groups:
                g.weight /= total


def build_rig_and_export(args: argparse.Namespace) -> None:
    clear_scene()
    input_path = Path(args.input)
    output_path = Path(args.output)
    meta_path = Path(args.meta)

    face_layout: dict = {}
    if args.face_layout and Path(args.face_layout).is_file():
        face_layout = json.loads(Path(args.face_layout).read_text(encoding="utf-8"))

    mat_info: Dict[str, dict] = {}
    if args.mat_info and Path(args.mat_info).is_file():
        mat_info = json.loads(Path(args.mat_info).read_text(encoding="utf-8"))

    mesh_objs = import_model(input_path)
    if not mesh_objs:
        raise RuntimeError(f"No meshes imported from {input_path}")

    apply_all_transforms(mesh_objs)
    fix_materials(mat_info)

    # Check if already rigged (e.g. Roblox Studio glTF export)
    existing_armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]

    # First pass identify Player* body meshes for clean height normalization
    raw_players = [o for o in mesh_objs if re.match(r"^Player\d+", o.name, re.IGNORECASE) and len(o.data.vertices) > 0]
    body_objs = raw_players if len(raw_players) >= 5 else mesh_objs
    b_mn, b_mx = world_bounds(body_objs)
    all_mn, all_mx = world_bounds(mesh_objs)

    # Use body height (feet to top of head) for consistent 1.50m humanoid scale
    body_h = max(b_mx.z - b_mn.z, 0.1)
    scale_factor = args.target_height / body_h
    center_x = (b_mn.x + b_mx.x) * 0.5
    center_y = (b_mn.y + b_mx.y) * 0.5
    floor_z = all_mn.z
    offset_vec = Vector((-center_x, -center_y, -floor_z))

    # Transform every mesh to floor z=0, centered X/Y, target height
    for obj in mesh_objs:
        for v in obj.data.vertices:
            v.co = (v.co + offset_vec) * scale_factor
        obj.data.update()

    # Classify parts AFTER normalization so all bounding boxes are in meters
    parts = classify_roblox_parts(mesh_objs)
    body_objs = [p[0] for p in parts["all_players"]] if parts["all_players"] else mesh_objs

    # Recompute normalized bounds
    b_mn, b_mx = world_bounds(body_objs)
    all_mn, all_mx = world_bounds(mesh_objs)

    # Extract anatomical landmarks
    head_obj: Optional[bpy.types.Object] = parts["head"]
    hips_obj: Optional[bpy.types.Object] = parts["hips_torso"]
    chest_obj: Optional[bpy.types.Object] = parts["chest_torso"]

    if head_obj is not None:
        hd_mn, hd_mx, hd_c = obj_world_bbox(head_obj)
    else:
        hd_c = Vector((0.0, 0.0, b_mn.z + (b_mx.z - b_mn.z) * 0.88))
        hd_mn = Vector((-0.14, -0.14, b_mn.z + (b_mx.z - b_mn.z) * 0.78))
        hd_mx = Vector((0.14, 0.14, b_mx.z))

    if chest_obj is not None:
        ch_mn, ch_mx, ch_c = obj_world_bbox(chest_obj)
    else:
        ch_mn = Vector((-0.24, -0.14, b_mn.z + (b_mx.z - b_mn.z) * 0.48))
        ch_mx = Vector((0.24, 0.14, hd_mn.z))
        ch_c = (ch_mn + ch_mx) * 0.5

    if hips_obj is not None:
        hp_mn, hp_mx, hp_c = obj_world_bbox(hips_obj)
    else:
        hp_mn = Vector((-0.23, -0.13, b_mn.z + (b_mx.z - b_mn.z) * 0.42))
        hp_mx = Vector((0.23, 0.13, ch_mn.z + 0.05))
        hp_c = (hp_mn + hp_mx) * 0.5

    hips_z = (hp_mn.z + hp_mx.z) * 0.5
    torso_h = max(ch_mx.z - ch_mn.z, 0.12)
    spine_z = ch_mn.z + torso_h * 0.14
    chest_z = ch_mn.z + torso_h * 0.45
    upper_chest_z = ch_mn.z + torso_h * 0.76
    neck_z = hd_mn.z - 0.01
    head_z = hd_mn.z + (hd_mx.z - hd_mn.z) * 0.15
    head_top_z = hd_mx.z

    # Shoulder & Arm landmarks
    # Note: In Blender +X is Right, -X is Left!
    # Place each shoulder pivot at the true centerline of the upper arm's shoulder cap:
    #   pivot = (arm_center_x, arm_center_y, arm_top_z - arm_width * 0.55)
    # Rotating 90 deg around this centered pivot keeps the bone dead-center inside the arm
    # and ensures rotating 60..90 deg back down at runtime returns cleanly to the natural
    # non-clipping Roblox standing slot without swinging into the torso, collar, or shoulder plush.
    if parts["right_arm"]:
        ra_top_mn, ra_top_mx, ra_top_c = obj_world_bbox(parts["right_arm"][0][0])
        r_arm_w = max(ra_top_mx.x - ra_top_mn.x, 0.12)
        r_arm_cx = (ra_top_mn.x + ra_top_mx.x) * 0.5
        r_arm_cy = (ra_top_mn.y + ra_top_mx.y) * 0.5
        r_pivot_z = min(ra_top_mx.z, ch_mx.z) - r_arm_w * 0.55
        r_shoulder_pivot = Vector((r_arm_cx, r_arm_cy, r_pivot_z))
    else:
        r_arm_w = 0.22
        r_shoulder_pivot = Vector((ch_mx.x + 0.11, ch_c.y, ch_mx.z - 0.12))

    if parts["left_arm"]:
        la_top_mn, la_top_mx, la_top_c = obj_world_bbox(parts["left_arm"][0][0])
        l_arm_w = max(la_top_mx.x - la_top_mn.x, 0.12)
        l_arm_cx = (la_top_mn.x + la_top_mx.x) * 0.5
        l_arm_cy = (la_top_mn.y + la_top_mx.y) * 0.5
        l_pivot_z = min(la_top_mx.z, ch_mx.z) - l_arm_w * 0.55
        l_shoulder_pivot = Vector((l_arm_cx, l_arm_cy, l_pivot_z))
    else:
        l_arm_w = 0.22
        l_shoulder_pivot = Vector((ch_mn.x - 0.11, ch_c.y, ch_mx.z - 0.12))

    shoulder_z = (r_shoulder_pivot.z + l_shoulder_pivot.z) * 0.5

    # Rotate arms into clean T-pose if they are hanging vertically
    def arm_is_vertical(arm_list) -> bool:
        if not arm_list:
            return False
        mn_a = Vector((1e9, 1e9, 1e9))
        mx_a = Vector((-1e9, -1e9, -1e9))
        for obj, _, _, _ in arm_list:
            o_mn, o_mx, _ = obj_world_bbox(obj)
            mn_a.x = min(mn_a.x, o_mn.x); mn_a.z = min(mn_a.z, o_mn.z)
            mx_a.x = max(mx_a.x, o_mx.x); mx_a.z = max(mx_a.z, o_mx.z)
        return (mx_a.z - mn_a.z) > (mx_a.x - mn_a.x) * 1.15

    r_rot_mat = Matrix.Rotation(-math.pi / 2.0, 4, "Y")
    l_rot_mat = Matrix.Rotation(+math.pi / 2.0, 4, "Y")

    r_arm_rotated = False
    l_arm_rotated = False
    if arm_is_vertical(parts["right_arm"]):
        for obj, _, _, _ in parts["right_arm"]:
            rotate_obj_around_pivot(obj, r_shoulder_pivot, r_rot_mat)
        r_arm_rotated = True

    if arm_is_vertical(parts["left_arm"]):
        for obj, _, _, _ in parts["left_arm"]:
            rotate_obj_around_pivot(obj, l_shoulder_pivot, l_rot_mat)
        l_arm_rotated = True

    # Lift any shoulder-perched accessories (e.g. shoulder plushies) slightly (+2.0cm)
    # so blocky shoulder corners clear their base across all A-pose / idle angles.
    for obj, mn, mx, c in parts["handles"]:
        if c.z >= shoulder_z - 0.02 and abs(c.x) > ch_mx.x * 0.75 and mn.z > shoulder_z - 0.05:
            for v in obj.data.vertices:
                v.co.z += 0.020
            obj.data.update()

    # Measure arm bone X coordinates after T-pose (place wrist hinge at 16% cuff seam for clean 3-DOF mitt-hand mocap)
    if parts["right_arm"]:
        r_ua_mn, r_ua_mx, _ = obj_world_bbox(parts["right_arm"][0][0])
        r_ha_mn, r_ha_mx, _ = obj_world_bbox(parts["right_arm"][-1][0])
        r_upper_arm_x = r_shoulder_pivot.x
        wrist_ratio = 0.16 if len(parts["right_arm"]) >= 3 else 0.72
        r_hand_x = r_ha_mn.x + (r_ha_mx.x - r_ha_mn.x) * wrist_ratio
        r_hand_tip_x = max(r_ha_mx.x, r_hand_x + 0.07)
        if len(parts["right_arm"]) >= 2:
            r_la_mn, r_la_mx, _ = obj_world_bbox(parts["right_arm"][1][0])
            r_lower_arm_x = (r_ua_mx.x + r_la_mn.x) * 0.5
        else:
            r_lower_arm_x = r_upper_arm_x + (r_hand_x - r_upper_arm_x) * 0.48
    else:
        r_upper_arm_x = r_shoulder_pivot.x
        r_lower_arm_x = r_upper_arm_x + 0.25
        r_hand_x = r_upper_arm_x + 0.50
        r_hand_tip_x = r_upper_arm_x + 0.62

    if parts["left_arm"]:
        l_ua_mn, l_ua_mx, _ = obj_world_bbox(parts["left_arm"][0][0])
        l_ha_mn, l_ha_mx, _ = obj_world_bbox(parts["left_arm"][-1][0])
        l_upper_arm_x = l_shoulder_pivot.x
        wrist_ratio_l = 0.16 if len(parts["left_arm"]) >= 3 else 0.72
        l_hand_x = l_ha_mx.x - (l_ha_mx.x - l_ha_mn.x) * wrist_ratio_l
        l_hand_tip_x = min(l_ha_mn.x, l_hand_x - 0.07)
        if len(parts["left_arm"]) >= 2:
            l_la_mn, l_la_mx, _ = obj_world_bbox(parts["left_arm"][1][0])
            l_lower_arm_x = (l_ua_mn.x + l_la_mx.x) * 0.5
        else:
            l_lower_arm_x = l_upper_arm_x + (l_hand_x - l_upper_arm_x) * 0.48
    else:
        l_upper_arm_x = l_shoulder_pivot.x
        l_lower_arm_x = l_upper_arm_x - 0.25
        l_hand_x = l_upper_arm_x - 0.50
        l_hand_tip_x = l_upper_arm_x - 0.62

    # Leg landmarks
    def leg_landmarks(leg_list, default_x: float):
        if not leg_list:
            return default_x, hp_mn.z, hp_mn.z * 0.52, 0.06
        ul_mn, ul_mx, ul_c = obj_world_bbox(leg_list[0][0])
        ft_mn, ft_mx, ft_c = obj_world_bbox(leg_list[-1][0])
        lx = ul_c.x
        hip_z = ul_mx.z - 0.04
        if len(leg_list) >= 2:
            ll_mn, ll_mx, _ = obj_world_bbox(leg_list[1][0])
            knee_z = (ul_mn.z + ll_mx.z) * 0.5
        else:
            knee_z = ft_mn.z + (hip_z - ft_mn.z) * 0.5
        ankle_z = ft_mx.z - 0.01 if len(leg_list) >= 3 else ft_mn.z + 0.06
        return lx, hip_z, knee_z, ankle_z

    r_leg_x, r_hip_z, r_knee_z, r_ankle_z = leg_landmarks(parts["right_leg"], 0.12)
    l_leg_x, l_hip_z, l_knee_z, l_ankle_z = leg_landmarks(parts["left_leg"], -0.12)

    # Create Armature
    arm_data = bpy.data.armatures.new("VRM_Armature")
    arm_obj = bpy.data.objects.new("Armature", arm_data)
    bpy.context.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj

    bpy.ops.object.mode_set(mode="EDIT")
    eb = arm_data.edit_bones

    def add_bone(name: str, head_pt: Tuple[float, float, float], tail_pt: Tuple[float, float, float], parent_name: Optional[str] = None, roll_axis: Tuple[float, float, float] = (0, 1, 0)):
        b = eb.new(name)
        b.head = Vector(head_pt)
        b.tail = Vector(tail_pt)
        if (b.tail - b.head).length < 0.005:
            b.tail = b.head + Vector((0, 0, 0.04))
        if parent_name and parent_name in eb:
            b.parent = eb[parent_name]
        b.align_roll(Vector(roll_axis))
        return b

    # Core Humanoid Skeleton (VRM 0.0 required + recommended + upperChest for smooth mocap spine twist)
    add_bone("hips", (0.0, ch_c.y, hips_z), (0.0, ch_c.y, spine_z), None)
    add_bone("spine", (0.0, ch_c.y, spine_z), (0.0, ch_c.y, chest_z), "hips")
    add_bone("chest", (0.0, ch_c.y, chest_z), (0.0, ch_c.y, upper_chest_z), "spine")
    add_bone("upperChest", (0.0, ch_c.y, upper_chest_z), (0.0, ch_c.y, neck_z), "chest")
    add_bone("neck", (0.0, hd_c.y, neck_z), (0.0, hd_c.y, head_z), "upperChest")
    add_bone("head", (0.0, hd_c.y, head_z), (0.0, hd_c.y, head_top_z), "neck")

    # Right Arm (+X) — centered along r_shoulder_pivot.y and r_shoulder_pivot.z
    add_bone("rightShoulder", (ch_mx.x * 0.45, r_shoulder_pivot.y, r_shoulder_pivot.z), (r_upper_arm_x, r_shoulder_pivot.y, r_shoulder_pivot.z), "upperChest", (0, 0, 1))
    add_bone("rightUpperArm", (r_upper_arm_x, r_shoulder_pivot.y, r_shoulder_pivot.z), (r_lower_arm_x, r_shoulder_pivot.y, r_shoulder_pivot.z), "rightShoulder", (0, 0, 1))
    add_bone("rightLowerArm", (r_lower_arm_x, r_shoulder_pivot.y, r_shoulder_pivot.z), (r_hand_x, r_shoulder_pivot.y, r_shoulder_pivot.z), "rightUpperArm", (0, 0, 1))
    add_bone("rightHand", (r_hand_x, r_shoulder_pivot.y, r_shoulder_pivot.z), (r_hand_tip_x, r_shoulder_pivot.y, r_shoulder_pivot.z), "rightLowerArm", (0, 0, 1))

    # Left Arm (-X) — centered along l_shoulder_pivot.y and l_shoulder_pivot.z
    add_bone("leftShoulder", (ch_mn.x * 0.45, l_shoulder_pivot.y, l_shoulder_pivot.z), (l_upper_arm_x, l_shoulder_pivot.y, l_shoulder_pivot.z), "upperChest", (0, 0, 1))
    add_bone("leftUpperArm", (l_upper_arm_x, l_shoulder_pivot.y, l_shoulder_pivot.z), (l_lower_arm_x, l_shoulder_pivot.y, l_shoulder_pivot.z), "leftShoulder", (0, 0, 1))
    add_bone("leftLowerArm", (l_lower_arm_x, l_shoulder_pivot.y, l_shoulder_pivot.z), (l_hand_x, l_shoulder_pivot.y, l_shoulder_pivot.z), "leftUpperArm", (0, 0, 1))
    add_bone("leftHand", (l_hand_x, l_shoulder_pivot.y, l_shoulder_pivot.z), (l_hand_tip_x, l_shoulder_pivot.y, l_shoulder_pivot.z), "leftLowerArm", (0, 0, 1))

    # Right Leg (+X)
    add_bone("rightUpperLeg", (r_leg_x, hp_c.y, r_hip_z), (r_leg_x, hp_c.y, r_knee_z), "hips", (0, 1, 0))
    add_bone("rightLowerLeg", (r_leg_x, hp_c.y, r_knee_z), (r_leg_x, hp_c.y, r_ankle_z), "rightUpperLeg", (0, 1, 0))
    add_bone("rightFoot", (r_leg_x, hp_c.y, r_ankle_z), (r_leg_x, hp_c.y + 0.14, 0.01), "rightLowerLeg", (0, 0, 1))

    # Left Leg (-X)
    add_bone("leftUpperLeg", (l_leg_x, hp_c.y, l_hip_z), (l_leg_x, hp_c.y, l_knee_z), "hips", (0, 1, 0))
    add_bone("leftLowerLeg", (l_leg_x, hp_c.y, l_knee_z), (l_leg_x, hp_c.y, l_ankle_z), "leftUpperLeg", (0, 1, 0))
    add_bone("leftFoot", (l_leg_x, hp_c.y, l_ankle_z), (l_leg_x, hp_c.y + 0.14, 0.01), "leftLowerLeg", (0, 0, 1))

    # Optional Spring Bones for Cape / Back Accessory
    spring_groups = []
    cape_objs = []
    if args.enable_spring_bones:
        for obj, mn, mx, c in parts["handles"]:
            # Back accessory extending behind torso (-Y) and below chest
            if mn.y < ch_mn.y - 0.08 and mn.z < chest_z and (mx.z - mn.z) > 0.45:
                cape_objs.append((obj, mn, mx, c))
        if cape_objs:
            c_mn_z = min(item[1].z for item in cape_objs)
            c_back_y = min(item[1].y for item in cape_objs)
            z_top = min(chest_z, max(item[2].z for item in cape_objs) - 0.12)
            z_mid = z_top - (z_top - c_mn_z) * 0.45
            z_bot = c_mn_z + 0.04
            y_top = ch_mn.y - 0.03
            y_mid = (y_top + c_back_y) * 0.55
            y_bot = c_back_y + 0.05
            add_bone("cape_0", (0.0, y_top, z_top), (0.0, y_mid, z_mid), "upperChest")
            add_bone("cape_1", (0.0, y_mid, z_mid), (0.0, y_bot, z_bot), "cape_0")
            spring_groups.append({
                "comment": "Cape",
                "stiffiness": 0.95,
                "gravityPower": 0.28,
                "gravityDir": {"x": 0.0, "y": -1.0, "z": 0.0},
                "dragForce": 0.55,
                "hitRadius": 0.035,
                # In VRM 0.0 VRMSpringBone, 'bones' lists root bones of each chain (children are traversed automatically)
                "bones": ["cape_0"],
            })

    bpy.ops.object.mode_set(mode="OBJECT")

    # Assign smooth blended weights across joints so mocap bends, forearm twists, and torso leans look fluid
    def _smoothstep(edge0: float, edge1: float, x: float) -> float:
        if abs(edge1 - edge0) < 1e-6:
            return 1.0 if x >= edge1 else 0.0
        t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
        return t * t * (3.0 - 2.0 * t)

    if parts["mode"] == "roblox_split":
        if head_obj:
            assign_vertex_group(head_obj, "head")
        if hips_obj and hips_obj != chest_obj:
            # Blend hips -> spine smoothly across waist
            mn, mx, _ = obj_world_bbox(hips_obj)
            h_span = max(mx.z - mn.z, 0.01)
            w_h, w_s = {}, {}
            for v in hips_obj.data.vertices:
                t = (v.co.z - mn.z) / h_span
                ws = 0.50 * _smoothstep(0.38, 0.96, t)
                w_h[v.index] = 1.0 - ws
                if ws > 0.0:
                    w_s[v.index] = ws
            assign_vertex_group(hips_obj, "hips", w_h)
            if w_s:
                assign_vertex_group(hips_obj, "spine", w_s)
        if chest_obj:
            # Smooth 4-bone distribution across spine -> chest -> upperChest (plus subtle hips base overlap)
            mn, mx, _ = obj_world_bbox(chest_obj)
            c_span = max(mx.z - mn.z, 0.01)
            w_h, w_s, w_c, w_uc = {}, {}, {}, {}
            for v in chest_obj.data.vertices:
                t = (v.co.z - mn.z) / c_span
                wh = 0.35 * (1.0 - _smoothstep(0.0, 0.22, t))
                rem = 1.0 - wh
                # Smooth partition between spine (0..0.38), chest (0.25..0.75), upperChest (0.62..1.0)
                w_uc_raw = _smoothstep(0.55, 0.88, t)
                w_s_raw = 1.0 - _smoothstep(0.12, 0.45, t)
                w_c_raw = max(0.0, 1.0 - w_s_raw - w_uc_raw)
                tot = w_s_raw + w_c_raw + w_uc_raw
                if tot < 1e-6:
                    w_c_raw, tot = 1.0, 1.0
                if wh > 1e-4:
                    w_h[v.index] = wh
                w_s[v.index] = rem * (w_s_raw / tot)
                w_c[v.index] = rem * (w_c_raw / tot)
                w_uc[v.index] = rem * (w_uc_raw / tot)
            if w_h:
                assign_vertex_group(chest_obj, "hips", w_h)
            assign_vertex_group(chest_obj, "spine", w_s)
            assign_vertex_group(chest_obj, "chest", w_c)
            assign_vertex_group(chest_obj, "upperChest", w_uc)

        # Limbs: supports R15 (3 parts), R6 (1 part), or 2-part with soft cross-joint feathering
        def weight_limb(
            limb_list,
            b_root: str,
            b_top: str,
            b_mid: str,
            b_bot: str,
            axis: str,
            prox_joint: float,
            mid_joint: float,
            dist_joint: float,
        ):
            n = len(limb_list)
            if n == 0:
                return
            if n >= 3:
                # Part 0: UpperArm / UpperLeg — feather proximal collar/hip & distal elbow/knee seam
                up_obj = limb_list[0][0]
                wr0, wt0, wm0 = {}, {}, {}
                prox_band = 0.050
                mid_band = 0.042
                for v in up_obj.data.vertices:
                    cval = abs(v.co.x) if axis == "X" else v.co.z
                    # Proximity to shoulder/hip root
                    w_root = 0.28 * (1.0 - _smoothstep(0.0, prox_band, abs(cval - abs(prox_joint)))) if axis == "X" else 0.25 * _smoothstep(prox_joint - 0.025, prox_joint + 0.035, v.co.z)
                    # Proximity to elbow/knee seam (mid_joint)
                    d_mid = abs(mid_joint) - cval if axis == "X" else cval - mid_joint
                    w_mid = 0.42 * (1.0 - _smoothstep(-mid_band, mid_band * 0.5, d_mid)) if axis == "X" else 0.42 * (1.0 - _smoothstep(-mid_band * 0.5, mid_band, cval - mid_joint))
                    w_top = max(0.25, 1.0 - w_root - w_mid)
                    tot = w_root + w_top + w_mid
                    if w_root > 1e-4:
                        wr0[v.index] = w_root / tot
                    wt0[v.index] = w_top / tot
                    if w_mid > 1e-4:
                        wm0[v.index] = w_mid / tot
                if wr0:
                    assign_vertex_group(up_obj, b_root, wr0)
                assign_vertex_group(up_obj, b_top, wt0)
                if wm0:
                    assign_vertex_group(up_obj, b_mid, wm0)

                # Part 1: LowerArm / LowerLeg — feather elbow/knee top & wrist/ankle cuff seam
                lo_obj = limb_list[1][0]
                wt1, wm1, wb1 = {}, {}, {}
                dist_band = 0.026
                for v in lo_obj.data.vertices:
                    cval = abs(v.co.x) if axis == "X" else v.co.z
                    if axis == "X":
                        # Near elbow (cval close to |mid_joint|): feather up to 44% b_top so pronation twist & elbow bend stay smooth
                        w_top = 0.44 * (1.0 - _smoothstep(abs(mid_joint) - 0.012, abs(mid_joint) + mid_band, cval))
                        # Near wrist (cval close to |dist_joint|): feather up to 34% b_bot
                        w_bot = 0.34 * _smoothstep(abs(dist_joint) - dist_band, abs(dist_joint) + 0.010, cval)
                    else:
                        # Near knee (v.co.z close to mid_joint): feather up to 44% b_top
                        w_top = 0.44 * _smoothstep(mid_joint - mid_band, mid_joint + 0.012, cval)
                        # Near ankle (v.co.z close to dist_joint): feather up to 32% b_bot
                        w_bot = 0.32 * (1.0 - _smoothstep(dist_joint - 0.010, dist_joint + dist_band, cval))
                    w_mid = max(0.30, 1.0 - w_top - w_bot)
                    tot = w_top + w_mid + w_bot
                    if w_top > 1e-4:
                        wt1[v.index] = w_top / tot
                    wm1[v.index] = w_mid / tot
                    if w_bot > 1e-4:
                        wb1[v.index] = w_bot / tot
                if wt1:
                    assign_vertex_group(lo_obj, b_top, wt1)
                assign_vertex_group(lo_obj, b_mid, wm1)
                if wb1:
                    assign_vertex_group(lo_obj, b_bot, wb1)

                # Part 2+: Hand / Foot — feather proximal wrist/ankle edge slightly to forearm/shin
                for extra in limb_list[2:]:
                    ex_obj = extra[0]
                    wm2, wb2 = {}, {}
                    for v in ex_obj.data.vertices:
                        cval = abs(v.co.x) if axis == "X" else v.co.z
                        if axis == "X":
                            w_mid = 0.28 * (1.0 - _smoothstep(abs(dist_joint) - 0.008, abs(dist_joint) + 0.022, cval))
                        else:
                            w_mid = 0.26 * _smoothstep(dist_joint - 0.018, dist_joint + 0.012, cval)
                        if w_mid > 1e-4:
                            wm2[v.index] = w_mid
                        wb2[v.index] = 1.0 - w_mid
                    if wm2:
                        assign_vertex_group(ex_obj, b_mid, wm2)
                    assign_vertex_group(ex_obj, b_bot, wb2)
            elif n == 2:
                assign_vertex_group(limb_list[0][0], b_top)
                dist_obj = limb_list[1][0]
                d_coords = [abs(v.co.x) if axis == "X" else -v.co.z for v in dist_obj.data.vertices]
                dc_min, dc_max = min(d_coords), max(d_coords)
                d_span = max(dc_max - dc_min, 0.01)
                wm, wb = {}, {}
                for v, cval in zip(dist_obj.data.vertices, d_coords):
                    t = (cval - dc_min) / d_span
                    if t < 0.72:
                        b = max(0.0, (t - 0.64) / 0.16)
                        wm[v.index] = 1.0 - b
                        if b > 0.0:
                            wb[v.index] = b
                    else:
                        b = min(1.0, 0.5 + (t - 0.72) / 0.16)
                        if 1.0 - b > 0.0:
                            wm[v.index] = 1.0 - b
                        wb[v.index] = b
                assign_vertex_group(dist_obj, b_mid, wm)
                assign_vertex_group(dist_obj, b_bot, wb)
            else:
                obj = limb_list[0][0]
                coords = [abs(v.co.x) if axis == "X" else -v.co.z for v in obj.data.vertices]
                c_min, c_max = min(coords), max(coords)
                span = max(c_max - c_min, 0.01)
                w1, w2, w3 = {}, {}, {}
                for v, cval in zip(obj.data.vertices, coords):
                    t = (cval - c_min) / span
                    if t < 0.45:
                        b = max(0.0, (t - 0.35) / 0.2)
                        w1[v.index] = 1.0 - b
                        w2[v.index] = b
                    elif t < 0.80:
                        b = max(0.0, (t - 0.72) / 0.16)
                        w2[v.index] = 1.0 - b
                        w3[v.index] = b
                    else:
                        w3[v.index] = 1.0
                assign_vertex_group(obj, b_top, w1)
                assign_vertex_group(obj, b_mid, w2)
                assign_vertex_group(obj, b_bot, w3)

        weight_limb(parts["right_arm"], "rightShoulder", "rightUpperArm", "rightLowerArm", "rightHand", "X", r_upper_arm_x, r_lower_arm_x, r_hand_x)
        weight_limb(parts["left_arm"], "leftShoulder", "leftUpperArm", "leftLowerArm", "leftHand", "X", l_upper_arm_x, l_lower_arm_x, l_hand_x)
        weight_limb(parts["right_leg"], "hips", "rightUpperLeg", "rightLowerLeg", "rightFoot", "Z", r_hip_z, r_knee_z, r_ankle_z)
        weight_limb(parts["left_leg"], "hips", "leftUpperLeg", "leftLowerLeg", "leftFoot", "Z", l_hip_z, l_knee_z, l_ankle_z)

        # Accessories (Handle*)
        cape_set = {item[0] for item in cape_objs}
        for obj, mn, mx, c in parts["handles"]:
            if obj in cape_set:
                # Upper cape anchors smoothly onto upperChest + chest, lower cape transfers into spring bones
                c_span = max(mx.z - mn.z, 0.01)
                w_uc, w_c0, w_c1 = {}, {}, {}
                for v in obj.data.vertices:
                    t = (mx.z - v.co.z) / c_span
                    if t < 0.30:
                        w_uc[v.index] = 1.0
                    elif t < 0.65:
                        b = (t - 0.30) / 0.35
                        w_uc[v.index] = 1.0 - b
                        w_c0[v.index] = b
                    else:
                        b = min(1.0, (t - 0.65) / 0.30)
                        w_c0[v.index] = 1.0 - b
                        w_c1[v.index] = b
                assign_vertex_group(obj, "upperChest", w_uc)
                assign_vertex_group(obj, "cape_0", w_c0)
                assign_vertex_group(obj, "cape_1", w_c1)
            elif c.z > hd_mn.z - 0.04 and abs(c.x) < hd_mx.x * 1.9:
                # Hair / Hat / Glasses / Head accessory -> head (with smooth upperChest drape if long hair extends past neck)
                if mn.z < neck_z - 0.06:
                    w_hd, w_uc = {}, {}
                    for v in obj.data.vertices:
                        if v.co.z >= neck_z:
                            w_hd[v.index] = 1.0
                        else:
                            t = min(1.0, (neck_z - v.co.z) / max(0.08, neck_z - mn.z))
                            w_hd[v.index] = 1.0 - 0.55 * t
                            w_uc[v.index] = 0.55 * t
                    assign_vertex_group(obj, "head", w_hd)
                    assign_vertex_group(obj, "upperChest", w_uc)
                else:
                    assign_vertex_group(obj, "head")
            elif c.z >= shoulder_z - 0.05 and c.x > ch_mx.x * 0.75:
                assign_vertex_group(obj, "rightShoulder")
            elif c.z >= shoulder_z - 0.05 and c.x < ch_mn.x * 0.75:
                assign_vertex_group(obj, "leftShoulder")
            elif c.z >= upper_chest_z:
                assign_vertex_group(obj, "upperChest")
            elif c.z >= spine_z:
                assign_vertex_group(obj, "chest")
            else:
                assign_vertex_group(obj, "hips")
    else:
        # Generic single/multi-mesh fallback: bind via Blender automatic bone heat / proximity
        bpy.ops.object.select_all(action="DESELECT")
        for o in mesh_objs:
            o.select_set(True)
        arm_obj.select_set(True)
        bpy.context.view_layer.objects.active = arm_obj
        try:
            bpy.ops.object.parent_set(type="ARMATURE_AUTO")
        except Exception:
            bpy.ops.object.parent_set(type="ARMATURE_ENVELOPE")

    # Add Non-Layered Facial Morphs directly on head_obj (re-assigning head weights to any new ribbon verts)
    morph_names: List[str] = []
    if args.enable_face_rig and head_obj is not None:
        morph_names = rig_head_features_nonlayered(
            head_obj=head_obj,
            face_layout=face_layout,
            mat_info=mat_info,
            input_dir=input_path.parent,
            mouth_style=args.mouth_style,
        )
        assign_vertex_group(head_obj, "head")

    # Normalize weights and join all meshes into one clean AvatarMesh
    for o in mesh_objs:
        if len(o.data.vertices) > 0:
            normalize_obj_weights(o)

    join_targets = [o for o in mesh_objs if len(o.data.vertices) > 0]
    bpy.ops.object.select_all(action="DESELECT")
    for o in join_targets:
        o.select_set(True)
    active_mesh = head_obj if head_obj in join_targets else join_targets[0]
    bpy.context.view_layer.objects.active = active_mesh
    if len(join_targets) > 1:
        bpy.ops.object.join()
    joined = bpy.context.view_layer.objects.active
    joined.name = "AvatarMesh"

    # CRITICAL: Remove unused vertex color layers (COLOR_0 / COLOR_1) so UniGLTF/UniVRM
    # in VNyan / VSeeFace never crashes on secondary vertex color attributes
    if hasattr(joined.data, "color_attributes"):
        while len(joined.data.color_attributes) > 0:
            joined.data.color_attributes.remove(joined.data.color_attributes[0])

    # CRITICAL: Force all shape keys to 0.0 so Neutral rest pose has zero active morphs
    if joined.data.shape_keys:
        for kb in joined.data.shape_keys.key_blocks:
            kb.value = 0.0

    # Parent joined mesh to Armature
    joined.parent = arm_obj
    mod = joined.modifiers.get("Armature")
    if mod is None:
        mod = joined.modifiers.new(name="Armature", type="ARMATURE")
    mod.object = arm_obj

    # Collect material info in final slot order
    final_materials = []
    for slot in joined.material_slots:
        m = slot.material
        if not m:
            continue
        info = mat_info.get(m.name, {})
        bmode = info.get("blend_mode", "OPAQUE")
        if m.name == "FaceOverlaySkin" or m.name.startswith("FaceOverlay"):
            bmode = "OPAQUE"
        final_materials.append({
            "name": m.name,
            "blend_mode": bmode,
            "is_overlay_patch": m.name.startswith("FaceOverlay"),
        })

    # Export GLB
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    joined.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj

    output_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(output_path),
        export_format="GLB",
        use_selection=True,
        export_yup=True,
        export_apply=False,
        export_skins=True,
        export_morph=True,
        export_materials="EXPORT",
        export_texcoords=True,
        export_normals=True,
    )

    rig_meta = {
        "mode": parts["mode"],
        "target_height": args.target_height,
        "actual_height": float(all_mx.z - all_mn.z),
        "body_height": float(b_mx.z - b_mn.z),
        "human_bones": [
            "hips", "spine", "chest", "upperChest", "neck", "head",
            "leftShoulder", "leftUpperArm", "leftLowerArm", "leftHand",
            "rightShoulder", "rightUpperArm", "rightLowerArm", "rightHand",
            "leftUpperLeg", "leftLowerLeg", "leftFoot",
            "rightUpperLeg", "rightLowerLeg", "rightFoot",
        ],
        "morph_names": morph_names,
        "spring_groups": spring_groups,
        "materials": final_materials,
        "arm_rotated": {"right": r_arm_rotated, "left": l_arm_rotated},
    }
    meta_path.write_text(json.dumps(rig_meta, indent=2), encoding="utf-8")
    print(f"Exported rigged GLB -> {output_path} ({output_path.stat().st_size} bytes)")


if __name__ == "__main__":
    build_rig_and_export(parse_args())
