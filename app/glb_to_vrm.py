"""Convert a rigged Blender GLB into a UniVRM-compliant VRM 0.0 (.vrm) file.

Compatible with VNyan, VSeeFace, Warudo, Animaze, Unity UniVRM 0.x, and @pixiv/three-vrm.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


GLB_MAGIC = 0x46546C67  # "glTF"
GLB_VERSION = 2
CHUNK_JSON = 0x4E4F534A  # "JSON"
CHUNK_BIN = 0x004E4942   # "BIN\0"


VRM_PRESET_MAP = {
    "Neutral": "neutral",
    "A": "a",
    "I": "i",
    "U": "u",
    "E": "e",
    "O": "o",
    "Blink": "blink",
    "Blink_L": "blink_l",
    "Blink_R": "blink_r",
    "Joy": "joy",
    "Angry": "angry",
    "Sorrow": "sorrow",
    "Fun": "fun",
}


def read_glb(glb_path: Path) -> tuple[Dict[str, Any], bytes]:
    data = glb_path.read_bytes()
    if len(data) < 12:
        raise ValueError("Invalid GLB file (too short)")
    magic, version, total_len = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC or version != GLB_VERSION:
        raise ValueError(f"Unsupported GLB header: magic={magic:#x}, version={version}")

    offset = 12
    gltf_json: Optional[Dict[str, Any]] = None
    bin_data = b""

    while offset < len(data):
        chunk_len, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        chunk_bytes = data[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == CHUNK_JSON:
            gltf_json = json.loads(chunk_bytes.decode("utf-8"))
        elif chunk_type == CHUNK_BIN:
            bin_data = chunk_bytes

    if gltf_json is None:
        raise ValueError("Missing JSON chunk in GLB")
    return gltf_json, bin_data


def write_glb(out_path: Path, gltf_json: Dict[str, Any], bin_data: bytes) -> None:
    json_bytes = json.dumps(gltf_json, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    json_pad = (4 - (len(json_bytes) % 4)) % 4
    json_bytes += b" " * json_pad

    bin_pad = (4 - (len(bin_data) % 4)) % 4
    bin_bytes = bin_data + (b"\x00" * bin_pad)

    total_len = 12 + 8 + len(json_bytes)
    if bin_bytes:
        total_len += 8 + len(bin_bytes)

    header = struct.pack("<III", GLB_MAGIC, GLB_VERSION, total_len)
    json_hdr = struct.pack("<II", len(json_bytes), CHUNK_JSON)

    chunks = [header, json_hdr, json_bytes]
    if bin_bytes:
        bin_hdr = struct.pack("<II", len(bin_bytes), CHUNK_BIN)
        chunks.extend([bin_hdr, bin_bytes])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b"".join(chunks))


def _node_local_matrix(node: Dict[str, Any]) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape((4, 4), order="F")

    t = node.get("translation", [0.0, 0.0, 0.0])
    q = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    s = node.get("scale", [1.0, 1.0, 1.0])

    x, y, z, w = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = x * x + y * y + z * z + w * w
    if n > 0.0:
        inv = 1.0 / np.sqrt(n)
        x, y, z, w = x * inv, y * inv, z * inv, w * inv

    R = np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w), 0.0],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w), 0.0],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y), 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    S = np.diag([float(s[0]), float(s[1]), float(s[2]), 1.0])
    M = R @ S
    M[0, 3] = float(t[0])
    M[1, 3] = float(t[1])
    M[2, 3] = float(t[2])
    return M


def normalize_gltf_skeleton(gltf: Dict[str, Any], bin_data: bytes, hips_node: Optional[int]) -> bytes:
    """
    Freeze/normalize all skeleton & scene nodes to identity rotation (0,0,0,1) and unit scale (1,1,1)
    with pure translation offsets, and rewrite skin inverseBindMatrices to Translate(-world_pos).

    UniVRM (used by VNyan, VSeeFace, Warudo, and Unity Mecanim) requires VRM 0.0 humanoid bones
    to be pre-normalized in T-pose without Blender's bone-roll/180-deg local rotations.
    """
    nodes = gltf.get("nodes", [])
    if not nodes:
        return bin_data

    world_mats: Dict[int, np.ndarray] = {}
    parent_of: Dict[int, int] = {}

    def walk(n_idx: int, parent_mat: np.ndarray) -> None:
        w_mat = parent_mat @ _node_local_matrix(nodes[n_idx])
        world_mats[n_idx] = w_mat
        for ch in nodes[n_idx].get("children", []) or []:
            parent_of[ch] = n_idx
            walk(ch, w_mat)

    scene_idx = gltf.get("scene", 0)
    scenes = gltf.get("scenes", [])
    root_indices = scenes[scene_idx].get("nodes", []) if scenes else list(range(len(nodes)))
    eye4 = np.eye(4, dtype=np.float64)
    for r_idx in root_indices:
        walk(r_idx, eye4)
    for idx in range(len(nodes)):
        if idx not in world_mats:
            walk(idx, eye4)

    # Verify mesh nodes have identity world transform before normalizing IBMs
    for idx, nd in enumerate(nodes):
        if "mesh" in nd and not np.allclose(world_mats[idx], eye4, atol=1e-3):
            return bin_data

    world_pos = {idx: mat[:3, 3].copy() for idx, mat in world_mats.items()}
    joint_set = {j for skin in gltf.get("skins", []) for j in skin.get("joints", [])}

    for idx, nd in enumerate(nodes):
        nd.pop("rotation", None)
        nd.pop("scale", None)
        nd.pop("matrix", None)
        p_pos = world_pos[parent_of[idx]] if idx in parent_of else np.zeros(3, dtype=np.float64)
        rel = world_pos[idx] - p_pos
        if idx in joint_set or float(np.linalg.norm(rel)) > 1e-7:
            nd["translation"] = [round(float(rel[0]), 7), round(float(rel[1]), 7), round(float(rel[2]), 7)]
        else:
            nd.pop("translation", None)

    buf = bytearray(bin_data)
    accessors = gltf.get("accessors", [])
    buffer_views = gltf.get("bufferViews", [])

    for skin in gltf.get("skins", []):
        if hips_node is not None and hips_node in skin.get("joints", []):
            skin["skeleton"] = hips_node
        ibm_idx = skin.get("inverseBindMatrices")
        if ibm_idx is None:
            continue
        acc = accessors[ibm_idx]
        bv = buffer_views[acc["bufferView"]]
        base_off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        joints = skin.get("joints", [])
        for k, j_idx in enumerate(joints):
            wp = world_pos[j_idx]
            # Column-major 4x4 Translate(-wp)
            mat_cols = (
                1.0, 0.0, 0.0, 0.0,
                0.0, 1.0, 0.0, 0.0,
                0.0, 0.0, 1.0, 0.0,
                float(-wp[0]), float(-wp[1]), float(-wp[2]), 1.0,
            )
            off = base_off + k * 64
            struct.pack_into("<16f", buf, off, *mat_cols)
        acc.pop("min", None)
        acc.pop("max", None)

    return bytes(buf)


def strip_unsupported_univrm_features(gltf: Dict[str, Any]) -> None:
    """
    Strip modern Blender 5.1 glTF extensions (e.g. KHR_materials_specular) and unused
    COLOR_0/COLOR_1 vertex attributes that crash legacy UniGLTF / UniVRM parsers in VNyan & VSeeFace.
    """
    for mat in gltf.get("materials", []):
        exts = mat.get("extensions")
        if isinstance(exts, dict):
            for k in list(exts.keys()):
                if k != "KHR_materials_unlit":
                    exts.pop(k, None)
            if not exts:
                mat.pop("extensions", None)

    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            attrs = prim.get("attributes", {})
            attrs.pop("COLOR_0", None)
            attrs.pop("COLOR_1", None)

    allowed_exts = {"VRM", "KHR_materials_unlit"}
    if "extensionsUsed" in gltf:
        gltf["extensionsUsed"] = [e for e in gltf["extensionsUsed"] if e in allowed_exts]
    if "extensionsRequired" in gltf:
        req = [e for e in gltf["extensionsRequired"] if e in allowed_exts]
        if req:
            gltf["extensionsRequired"] = req
        else:
            gltf.pop("extensionsRequired", None)


def _make_mtoon_material(
    mat_idx: int,
    gltf_mat: Dict[str, Any],
    meta_mat: Dict[str, Any],
    shader_mode: str = "mtoon",
) -> Dict[str, Any]:
    name = gltf_mat.get("name", f"Material_{mat_idx}")
    pbr = gltf_mat.get("pbrMetallicRoughness", {})
    base_color = list(pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0]))
    if len(base_color) < 4:
        base_color = (base_color + [1.0, 1.0, 1.0, 1.0])[:4]

    main_tex_info = pbr.get("baseColorTexture")
    main_tex_idx = main_tex_info.get("index") if isinstance(main_tex_info, dict) else None

    is_blend = meta_mat.get("blend_mode") == "BLEND" or gltf_mat.get("alphaMode") == "BLEND"
    blend_mode_val = 3.0 if is_blend else 0.0
    render_queue = 3000 if is_blend else 2000
    render_type = "Transparent" if is_blend else "Opaque"

    gltf_mat["alphaMode"] = "BLEND" if is_blend else "OPAQUE"

    shade_color = [
        round(base_color[0] * 0.82, 4),
        round(base_color[1] * 0.82, 4),
        round(base_color[2] * 0.86, 4),
        base_color[3],
    ]

    tex_props: Dict[str, int] = {}
    if main_tex_idx is not None:
        tex_props["_MainTex"] = int(main_tex_idx)
        tex_props["_ShadeTexture"] = int(main_tex_idx)

    shader_name = "VRM/MToon" if shader_mode == "mtoon" else "VRM/MToon"
    if shader_mode == "standard":
        shader_name = "Standard"
    elif shader_mode == "unlit":
        shader_name = "VRM/UnlitTransparent" if is_blend else "VRM/UnlitTexture"

    return {
        "name": name,
        "shader": shader_name,
        "renderQueue": render_queue,
        "floatProperties": {
            "_Cutoff": 0.5,
            "_BumpScale": 1.0,
            "_ReceiveShadowRate": 1.0,
            "_ShadingGradeRate": 1.0,
            "_ShadeShift": -0.15,
            "_ShadeToony": 0.72,
            "_LightColorAttenuation": 0.15,
            "_IndirectLightIntensity": 0.25,
            "_RimLightingMix": 0.0,
            "_RimFresnelPower": 1.0,
            "_RimLift": 0.0,
            "_OutlineWidth": 0.0,
            "_OutlineScaledMaxDistance": 1.0,
            "_OutlineLightingMix": 1.0,
            "_UvAnimScrollX": 0.0,
            "_UvAnimScrollY": 0.0,
            "_UvAnimRotate": 0.0,
            "_MToonVersion": 35.0,
            "_DebugMode": 0.0,
            "_BlendMode": blend_mode_val,
            "_OutlineWidthMode": 0.0,
            "_OutlineColorMode": 0.0,
            "_CullMode": 2.0,
            "_OutlineCullMode": 1.0,
            "_SrcBlend": 5.0 if is_blend else 1.0,
            "_DstBlend": 10.0 if is_blend else 0.0,
            "_ZWrite": 0.0 if is_blend else 1.0,
        },
        "vectorProperties": {
            "_Color": base_color,
            "_ShadeColor": shade_color,
            "_MainTex": [0.0, 0.0, 1.0, 1.0],
            "_ShadeTexture": [0.0, 0.0, 1.0, 1.0],
            "_BumpMap": [0.0, 0.0, 1.0, 1.0],
            "_ReceiveShadowTexture": [0.0, 0.0, 1.0, 1.0],
            "_ShadingGradeTexture": [0.0, 0.0, 1.0, 1.0],
            "_RimColor": [0.0, 0.0, 0.0, 1.0],
            "_RimTexture": [0.0, 0.0, 1.0, 1.0],
            "_SphereAdd": [0.0, 0.0, 1.0, 1.0],
            "_EmissionColor": [0.0, 0.0, 0.0, 1.0],
            "_EmissionMap": [0.0, 0.0, 1.0, 1.0],
            "_OutlineWidthTexture": [0.0, 0.0, 1.0, 1.0],
            "_OutlineColor": [0.0, 0.0, 0.0, 1.0],
            "_UvAnimMaskTexture": [0.0, 0.0, 1.0, 1.0],
        },
        "textureProperties": tex_props,
        "keywordMap": {
            "_ALPHABLEND_ON": is_blend,
        },
        "tagMap": {
            "RenderType": render_type,
        },
    }


def convert_glb_to_vrm(
    glb_path: Path,
    vrm_path: Path,
    rig_meta: Dict[str, Any],
    title: str = "Roblox Avatar",
    author: str = "RBLX2VRM Studio",
    shader_mode: str = "mtoon",
) -> Dict[str, Any]:
    gltf, bin_data = read_glb(glb_path)

    nodes = gltf.get("nodes", [])
    meshes = gltf.get("meshes", [])
    materials = gltf.get("materials", [])

    node_by_name: Dict[str, int] = {}
    for idx, n in enumerate(nodes):
        nname = n.get("name")
        if nname:
            node_by_name[nname] = idx

    # 1) Normalize skeleton to identity bone rotations & recompute inverseBindMatrices
    hips_node = node_by_name.get("hips")
    bin_data = normalize_gltf_skeleton(gltf, bin_data, hips_node=hips_node)

    # 2) Strip unsupported Blender 5.1 KHR_materials_specular & COLOR_0/COLOR_1 attributes
    strip_unsupported_univrm_features(gltf)

    # Build humanoid bones (strictly validated 19-20 core VRM 0.0 bones, zero dangling indices)
    canonical_bones = [
        "hips", "spine", "chest", "upperChest", "neck", "head",
        "leftShoulder", "leftUpperArm", "leftLowerArm", "leftHand",
        "rightShoulder", "rightUpperArm", "rightLowerArm", "rightHand",
        "leftUpperLeg", "leftLowerLeg", "leftFoot",
        "rightUpperLeg", "rightLowerLeg", "rightFoot",
    ]
    requested_bones = list(dict.fromkeys(rig_meta.get("human_bones") or canonical_bones))
    human_bones: List[Dict[str, Any]] = []
    for bname in requested_bones:
        n_idx = node_by_name.get(bname)
        if n_idx is not None and 0 <= n_idx < len(nodes):
            human_bones.append({
                "bone": bname,
                "node": n_idx,
                "useDefaultValues": True,
            })

    # Find mesh index & targetNames
    mesh_idx = 0
    target_names: List[str] = []
    for idx, m in enumerate(meshes):
        extras = m.get("extras") or {}
        if isinstance(extras, dict) and "targetNames" in extras:
            mesh_idx = idx
            target_names = list(extras["targetNames"])
            m["weights"] = [0.0] * len(target_names)
            break
    if not target_names and meshes:
        mesh_idx = 0

    name_to_morph_idx = {tname: i for i, tname in enumerate(target_names)}

    blend_shape_groups: List[Dict[str, Any]] = [
        {
            "name": "Neutral",
            "presetName": "neutral",
            "binds": [],
            "materialValues": [],
            "isBinary": False,
        }
    ]

    for bname, preset in VRM_PRESET_MAP.items():
        if bname == "Neutral":
            continue
        binds = []
        if bname in name_to_morph_idx:
            binds.append({
                "mesh": mesh_idx,
                "index": name_to_morph_idx[bname],
                "weight": 100.0,
            })
        blend_shape_groups.append({
            "name": bname,
            "presetName": preset,
            "binds": binds,
            "materialValues": [],
            "isBinary": False,
        })

    # Material properties
    meta_mats = {m["name"]: m for m in rig_meta.get("materials", []) if "name" in m}
    mat_props: List[Dict[str, Any]] = []
    for i, gmat in enumerate(materials):
        mname = gmat.get("name", f"Material_{i}")
        mmeta = meta_mats.get(mname, {})
        mat_props.append(_make_mtoon_material(i, gmat, mmeta, shader_mode=shader_mode))

    # FirstPerson
    head_node = node_by_name.get("head", 0)
    curve_default = [0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0, 0.0]
    first_person = {
        "firstPersonBone": head_node,
        "firstPersonBoneOffset": {"x": 0.0, "y": 0.06, "z": 0.0},
        "meshAnnotations": [
            {
                "mesh": mesh_idx,
                "firstPersonFlag": "Auto",
            }
        ],
        "lookAtTypeName": "Bone",
        "lookAtHorizontalInner": {"curve": curve_default, "xRange": 90.0, "yRange": 10.0},
        "lookAtHorizontalOuter": {"curve": curve_default, "xRange": 90.0, "yRange": 10.0},
        "lookAtVerticalDown": {"curve": curve_default, "xRange": 90.0, "yRange": 10.0},
        "lookAtVerticalUp": {"curve": curve_default, "xRange": 90.0, "yRange": 10.0},
    }

    # Secondary Animation (Spring Bones)
    bone_groups = []
    for sg in rig_meta.get("spring_groups", []):
        b_indices = [node_by_name[bn] for bn in sg.get("bones", []) if bn in node_by_name]
        if b_indices:
            bone_groups.append({
                "comment": sg.get("comment", "Spring"),
                "stiffiness": float(sg.get("stiffiness", 1.0)),
                "gravityPower": float(sg.get("gravityPower", 0.2)),
                "gravityDir": sg.get("gravityDir", {"x": 0.0, "y": -1.0, "z": 0.0}),
                "dragForce": float(sg.get("dragForce", 0.4)),
                "center": -1,
                "hitRadius": float(sg.get("hitRadius", 0.02)),
                "bones": b_indices,
                "colliderGroups": [],
            })

    # Use standard UniVRM-0.115.0 exporterVersion format so UniVRM's VRMVersion.ParseVersion
    # recognizes modern MToon v35 & normalized VRM 0.0 semantics instead of <0.54 legacy fallback
    vrm_ext = {
        "exporterVersion": "UniVRM-0.115.0",
        "specVersion": "0.0",
        "meta": {
            "title": title,
            "version": "1.0",
            "author": author,
            "contactInformation": "",
            "reference": "https://www.roblox.com/",
            "texture": -1,
            "allowedUserName": "OnlyAuthor",
            "violentUssageName": "Disallow",
            "sexualUssageName": "Disallow",
            "commercialUssageName": "Disallow",
            "otherPermissionUrl": "",
            "licenseName": "Redistribution_Prohibited",
            "otherLicenseUrl": "",
        },
        "humanoid": {
            "humanBones": human_bones,
            "armStretch": 0.05,
            "legStretch": 0.05,
            "upperArmTwist": 0.5,
            "lowerArmTwist": 0.5,
            "upperLegTwist": 0.5,
            "lowerLegTwist": 0.5,
            "feetSpacing": 0.0,
            "hasTranslationDoF": False,
        },
        "firstPerson": first_person,
        "blendShapeMaster": {
            "blendShapeGroups": blend_shape_groups,
        },
        "secondaryAnimation": {
            "boneGroups": bone_groups,
            "colliderGroups": [],
        },
        "materialProperties": mat_props,
    }

    gltf.setdefault("extensions", {})["VRM"] = vrm_ext
    ext_used = gltf.setdefault("extensionsUsed", [])
    if "VRM" not in ext_used:
        ext_used.append("VRM")

    write_glb(vrm_path, gltf, bin_data)

    return {
        "vrm_path": str(vrm_path),
        "size_bytes": vrm_path.stat().st_size,
        "human_bones_count": len(human_bones),
        "blendshapes_count": len(blend_shape_groups),
        "mapped_morphs": target_names,
        "materials_count": len(mat_props),
        "spring_groups_count": len(bone_groups),
    }
