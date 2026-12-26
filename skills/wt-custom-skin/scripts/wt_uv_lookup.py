"""
War Thunder 4-View Pixel <-> UV & 3D World Coordinate Lookup Cache (wt_uv_lookup.py).
Pure Python / NumPy / Blender 1-sample AOV implementation (Apache-2.0 License).

Capabilities:
  1. `build`: One-time fast Blender pass (1-sample nearest-neighbor Emission) that bakes
     a 2x2 four-view pixel lookup cache (`lookup_cache.npz`) storing per-pixel:
       - material slot ID
       - top-left UV coordinates (u, v)
       - metric 3D world position (x, y, z)
       - 3D world surface normal (nx, ny, nz)
     plus visual sheets `clay_4view.png` and `slots_4view.png`.
  2. `pick`: Sub-50ms pure NumPy reverse query (no Blender) from 4-view image pixel (X, Y)
     to exact material slot, UV coordinate, 2K/4K texture pixel, AND metric 3D world
     `center` + `proj_dir` ready for `skin_spec.json`.
  3. `proof`: Sub-second pure NumPy RGB texture proof (no Blender) mapping PNG / TGA /
     classic DX9 DDS textures directly back onto the 4-view clay sheet to verify text
     orientation, seam alignment, and decal framing before full Cycles rendering.
"""

import argparse
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import wt_env


def _slot_color(idx):
    """Deterministic high-contrast RGB palette per slot index (1-based)."""
    if idx <= 0:
        return (26, 32, 40)
    ang = idx * 2.39996323
    r = int(round(145 + 95 * math.cos(ang + 0.5)))
    g = int(round(145 + 95 * math.cos(ang - 1.6)))
    b = int(round(145 + 95 * math.cos(ang + 2.6)))
    return (max(40, min(250, r)), max(40, min(250, g)), max(40, min(250, b)))


def _slot_hex(rgb):
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _strip_tex_prefix(name):
    if not name:
        return ""
    s = Path(str(name)).stem.lower()
    s = re.sub(r"(_c|_n|_a|_ao|_dmg|_normal|_albedo)$", "", s)
    return s


def _dominant_proj_dir(nrm):
    """Suggest a clean skin_spec.json proj_dir token from a 3D surface normal."""
    nx, ny, nz = float(nrm[0]), float(nrm[1]), float(nrm[2])
    ax, ay, az = abs(nx), abs(ny), abs(nz)
    if az >= ax and az >= ay:
        return "top" if nz >= 0 else "bottom"
    if ax >= ay:
        return "front" if nx >= 0 else "back"
    return "left" if ny >= 0 else "right"


# ---------------------------------------------------------------------------
# Blender headless worker script (invoked by `build` subcommand)
# ---------------------------------------------------------------------------
_BLENDER_WORKER_CODE = r'''
import json, math, os, re, sys
import bpy
from mathutils import Vector
import numpy as np

argv = sys.argv
cfg_path = argv[argv.index("--") + 1]
cfg = json.loads(open(cfg_path, "r", encoding="utf-8").read())

gltf_path = cfg["gltf_path"]
tmp_dir = cfg["tmp_dir"]
tile_w = int(cfg["tile_w"])
tile_h = int(cfg["tile_h"])
alternate = bool(cfg["alternate"])
skip_glass = bool(cfg.get("skip_glass", True))

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=gltf_path)

# Gather visible mesh objects & material slots
ignore_re = re.compile(
    r"(glass|canopy|optic|scope|prop_blur|prop_circle|_fire$|_exhaust_fx$|shadow|collision|dm_|_dmg$)",
    re.IGNORECASE,
)

meshes = [o for o in bpy.context.scene.objects if o.type == "MESH" and len(o.data.polygons) > 0]
if not meshes:
    raise RuntimeError("No mesh objects found in glTF")

# Compute global world bounding box across non-ignored faces
min_v = [1e9, 1e9, 1e9]
max_v = [-1e9, -1e9, -1e9]

mat_to_slot = {}
slots_meta = []

def _mat_tex_stem(mat):
    if not mat or not mat.use_nodes:
        return ""
    for node in mat.node_tree.nodes:
        if node.type == "TEX_IMAGE" and node.image:
            nm = node.image.filepath or node.image.name
            stem = os.path.splitext(os.path.basename(nm))[0]
            if stem:
                return stem
    return ""

for obj in meshes:
    mw = obj.matrix_world
    me = obj.data
    has_active = False
    for m_idx, mat in enumerate(me.materials):
        mname = mat.name if mat else f"unnamed_{m_idx}"
        tstem = _mat_tex_stem(mat)
        if skip_glass and (ignore_re.search(mname) or ignore_re.search(tstem)):
            continue
        has_active = True
        if mname not in mat_to_slot:
            sid = len(slots_meta) + 1
            mat_to_slot[mname] = sid
            prefix = re.sub(r"(_c|_n|_a|_ao|_dmg|_normal|_albedo)$", "", tstem.lower()) if tstem else mname.lower()
            slots_meta.append({
                "slot_id": sid,
                "material_name": mname,
                "texture_stem": tstem,
                "texture_prefix": prefix,
            })
    if not me.materials:
        mname = f"{obj.name}_default"
        has_active = True
        if mname not in mat_to_slot:
            sid = len(slots_meta) + 1
            mat_to_slot[mname] = sid
            slots_meta.append({
                "slot_id": sid,
                "material_name": mname,
                "texture_stem": "",
                "texture_prefix": mname.lower(),
            })
    if has_active:
        for corner in obj.bound_box:
            wc = mw @ Vector(corner)
            for k in range(3):
                if wc[k] < min_v[k]: min_v[k] = float(wc[k])
                if wc[k] > max_v[k]: max_v[k] = float(wc[k])

if min_v[0] > max_v[0]:
    raise RuntimeError("Empty bounding box after filtering")

# Hide ignored materials by deleting their polygons from a working duplicate or hiding transparent shaders
# Cleaner: assign Transparent BSDF to ignored mats, and Emission shaders to active mats
span = [max(max_v[k] - min_v[k], 1e-4) for k in range(3)]
center = [(min_v[k] + max_v[k]) * 0.5 for k in range(3)]
diag = math.sqrt(span[0]**2 + span[1]**2 + span[2]**2)

def _build_pass_materials(mode):
    built = {}
    for obj in meshes:
        me = obj.data
        for i in range(len(me.materials)):
            orig = me.materials[i]
            mname = orig.name if orig else f"unnamed_{i}"
            key = (mode, mname)
            if key in built:
                me.materials[i] = built[key]
                continue
            m = bpy.data.materials.new(name=f"_lk_{mode}_{mname}")
            m.use_nodes = True
            nt = m.node_tree
            nt.nodes.clear()
            out_n = nt.nodes.new("ShaderNodeOutputMaterial")
            sid = mat_to_slot.get(mname, 0)
            if sid == 0:
                tr = nt.nodes.new("ShaderNodeBsdfTransparent")
                nt.links.new(tr.outputs["BSDF"], out_n.inputs["Surface"])
                built[key] = m
                me.materials[i] = m
                continue

            em = nt.nodes.new("ShaderNodeEmission")
            comb = nt.nodes.new("ShaderNodeCombineXYZ")
            if mode == "uv_slot":
                uvn = nt.nodes.new("ShaderNodeUVMap")
                sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                # frac(u), frac(1 - v), sid / 65535.0
                mu = nt.nodes.new("ShaderNodeMath"); mu.operation = "FRACT"
                subv = nt.nodes.new("ShaderNodeMath"); subv.operation = "SUBTRACT"
                subv.inputs[0].default_value = 1.0
                mv = nt.nodes.new("ShaderNodeMath"); mv.operation = "FRACT"
                nt.links.new(uvn.outputs["UV"], sep.inputs["Vector"])
                nt.links.new(sep.outputs["X"], mu.inputs[0])
                nt.links.new(sep.outputs["Y"], subv.inputs[1])
                nt.links.new(subv.outputs["Value"], mv.inputs[0])
                nt.links.new(mu.outputs["Value"], comb.inputs["X"])
                nt.links.new(mv.outputs["Value"], comb.inputs["Y"])
                comb.inputs["Z"].default_value = float(sid) / 65535.0
            elif mode == "world_pos":
                geo = nt.nodes.new("ShaderNodeNewGeometry")
                sub = nt.nodes.new("ShaderNodeVectorMath"); sub.operation = "SUBTRACT"
                sub.inputs[1].default_value = tuple(min_v)
                div = nt.nodes.new("ShaderNodeVectorMath"); div.operation = "DIVIDE"
                div.inputs[1].default_value = tuple(span)
                sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                nt.links.new(geo.outputs["Position"], sub.inputs[0])
                nt.links.new(sub.outputs["Vector"], div.inputs[0])
                nt.links.new(div.outputs["Vector"], sep.inputs["Vector"])
                nt.links.new(sep.outputs["X"], comb.inputs["X"])
                nt.links.new(sep.outputs["Y"], comb.inputs["Y"])
                nt.links.new(sep.outputs["Z"], comb.inputs["Z"])
            elif mode == "world_nrm":
                geo = nt.nodes.new("ShaderNodeNewGeometry")
                mul = nt.nodes.new("ShaderNodeVectorMath"); mul.operation = "SCALE"
                mul.inputs["Scale"].default_value = 0.5
                add = nt.nodes.new("ShaderNodeVectorMath"); add.operation = "ADD"
                add.inputs[1].default_value = (0.5, 0.5, 0.5)
                sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                nt.links.new(geo.outputs["Normal"], mul.inputs[0])
                nt.links.new(mul.outputs["Vector"], add.inputs[0])
                nt.links.new(add.outputs["Vector"], sep.inputs["Vector"])
                nt.links.new(sep.outputs["X"], comb.inputs["X"])
                nt.links.new(sep.outputs["Y"], comb.inputs["Y"])
                nt.links.new(sep.outputs["Z"], comb.inputs["Z"])

            nt.links.new(comb.outputs["Vector"], em.inputs["Color"])
            nt.links.new(em.outputs["Emission"], out_n.inputs["Surface"])
            built[key] = m
            me.materials[i] = m

# Preserve original material name list per mesh so switching modes maps cleanly
orig_mat_names = {}
for obj in meshes:
    orig_mat_names[obj.name] = [m.name if m else f"unnamed_{i}" for i, m in enumerate(obj.data.materials)]

def _build_mode_mats(mode):
    cache = {}
    for obj in meshes:
        me = obj.data
        names = orig_mat_names[obj.name]
        for i, mname in enumerate(names):
            if mname not in cache:
                m = bpy.data.materials.new(name=f"_lk_{mode}_{i}_{mname[:24]}")
                m.use_nodes = True
                nt = m.node_tree
                nt.nodes.clear()
                out_n = nt.nodes.new("ShaderNodeOutputMaterial")
                sid = mat_to_slot.get(mname, 0)
                if sid == 0:
                    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
                    nt.links.new(tr.outputs["BSDF"], out_n.inputs["Surface"])
                else:
                    em = nt.nodes.new("ShaderNodeEmission")
                    comb = nt.nodes.new("ShaderNodeCombineXYZ")
                    if mode == "uv_slot":
                        uvn = nt.nodes.new("ShaderNodeUVMap")
                        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                        mu = nt.nodes.new("ShaderNodeMath"); mu.operation = "FRACT"
                        subv = nt.nodes.new("ShaderNodeMath"); subv.operation = "SUBTRACT"
                        subv.inputs[0].default_value = 1.0
                        mv = nt.nodes.new("ShaderNodeMath"); mv.operation = "FRACT"
                        nt.links.new(uvn.outputs["UV"], sep.inputs["Vector"])
                        nt.links.new(sep.outputs["X"], mu.inputs[0])
                        nt.links.new(sep.outputs["Y"], subv.inputs[1])
                        nt.links.new(subv.outputs["Value"], mv.inputs[0])
                        nt.links.new(mu.outputs["Value"], comb.inputs["X"])
                        nt.links.new(mv.outputs["Value"], comb.inputs["Y"])
                        comb.inputs["Z"].default_value = float(sid) / 65535.0
                    elif mode == "world_pos":
                        geo = nt.nodes.new("ShaderNodeNewGeometry")
                        sub = nt.nodes.new("ShaderNodeVectorMath"); sub.operation = "SUBTRACT"
                        sub.inputs[1].default_value = tuple(min_v)
                        div = nt.nodes.new("ShaderNodeVectorMath"); div.operation = "DIVIDE"
                        div.inputs[1].default_value = tuple(span)
                        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                        nt.links.new(geo.outputs["Position"], sub.inputs[0])
                        nt.links.new(sub.outputs["Vector"], div.inputs[0])
                        nt.links.new(div.outputs["Vector"], sep.inputs["Vector"])
                        nt.links.new(sep.outputs["X"], comb.inputs["X"])
                        nt.links.new(sep.outputs["Y"], comb.inputs["Y"])
                        nt.links.new(sep.outputs["Z"], comb.inputs["Z"])
                    elif mode == "world_nrm":
                        geo = nt.nodes.new("ShaderNodeNewGeometry")
                        mul = nt.nodes.new("ShaderNodeVectorMath"); mul.operation = "SCALE"
                        mul.inputs["Scale"].default_value = 0.5
                        add = nt.nodes.new("ShaderNodeVectorMath"); add.operation = "ADD"
                        add.inputs[1].default_value = (0.5, 0.5, 0.5)
                        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                        nt.links.new(geo.outputs["Normal"], mul.inputs[0])
                        nt.links.new(mul.outputs["Vector"], add.inputs[0])
                        nt.links.new(add.outputs["Vector"], sep.inputs["Vector"])
                        nt.links.new(sep.outputs["X"], comb.inputs["X"])
                        nt.links.new(sep.outputs["Y"], comb.inputs["Y"])
                        nt.links.new(sep.outputs["Z"], comb.inputs["Z"])
                    nt.links.new(comb.outputs["Vector"], em.inputs["Color"])
                    nt.links.new(em.outputs["Emission"], out_n.inputs["Surface"])
                cache[mname] = m
            me.materials[i] = cache[mname]

# Configure Cycles for exact 1-sample nearest-neighbor raw AOV emission
sc = bpy.context.scene
sc.render.engine = "CYCLES"
sc.cycles.samples = 1
sc.cycles.use_adaptive_sampling = False
sc.cycles.use_denoising = False
sc.cycles.max_bounces = 0
sc.cycles.diffuse_bounces = 0
sc.cycles.glossy_bounces = 0
sc.cycles.transmission_bounces = 0
sc.cycles.volume_bounces = 0
sc.cycles.transparent_max_bounces = 8
sc.cycles.pixel_filter_type = "BOX"
sc.cycles.filter_width = 0.01
sc.render.use_persistent_data = True
sc.render.resolution_x = tile_w
sc.render.resolution_y = tile_h
sc.render.resolution_percentage = 100
sc.render.film_transparent = True
sc.render.image_settings.file_format = "OPEN_EXR"
sc.render.image_settings.color_mode = "RGBA"
sc.render.image_settings.color_depth = "32"
sc.view_settings.view_transform = "Raw"
sc.view_settings.look = "None"
sc.view_settings.exposure = 0.0
sc.view_settings.gamma = 1.0

# Try GPU if available, otherwise CPU (1-sample emission is blazing fast on both)
try:
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for btype in ("OPTIX", "CUDA", "HIP", "METAL"):
        try:
            prefs.compute_device_type = btype
            prefs.get_devices()
            devs = [d for d in prefs.devices if d.type == btype]
            if devs:
                for d in prefs.devices:
                    d.use = (d.type == btype)
                sc.cycles.device = "GPU"
                break
        except Exception:
            pass
except Exception:
    pass

# Empty black world
world = bpy.data.worlds.new("_lk_world")
world.use_nodes = True
world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.0
sc.world = world

# Setup orthographic camera
cam_data = bpy.data.cameras.new("_lk_cam")
cam_data.type = "ORTHO"
cam_data.clip_start = 0.05
cam_data.clip_end = max(200.0, diag * 20.0)
cam_obj = bpy.data.objects.new("_lk_cam", cam_data)
sc.collection.objects.link(cam_obj)
sc.camera = cam_obj

# 4 camera view directions (War Thunder glTF in Blender: +X front/nose or +Y depending on export;
# compute tight ortho_scale automatically from projected bounding box corners!)
if not alternate:
    views = [
        ("hero_front_left",  ( 0.72,  0.62,  0.34), (0, 0, 1)),
        ("top_planform",     ( 0.00,  0.00,  1.00), (0, 1, 0)),
        ("left_profile",     ( 0.00,  1.00,  0.04), (0, 0, 1)),
        ("right_profile",    ( 0.00, -1.00,  0.04), (0, 0, 1)),
    ]
else:
    views = [
        ("hero_rear_right",  (-0.72, -0.62,  0.34), (0, 0, 1)),
        ("bottom_belly",     ( 0.00,  0.00, -1.00), (0, 1, 0)),
        ("front_headon",     ( 1.00,  0.00,  0.04), (0, 0, 1)),
        ("rear_tailon",      (-1.00,  0.00,  0.04), (0, 0, 1)),
    ]

corners = [
    Vector((x, y, z))
    for x in (min_v[0], max_v[0])
    for y in (min_v[1], max_v[1])
    for z in (min_v[2], max_v[2])
]
c_vec = Vector(center)
aspect = float(tile_w) / float(tile_h)

def _aim_ortho(direction, up_hint):
    d = Vector(direction).normalized()
    dist = diag * 2.5
    cam_obj.location = c_vec + d * dist
    # Build look-at matrix cleanly
    z_axis = d
    up = Vector(up_hint).normalized()
    if abs(z_axis.dot(up)) > 0.99:
        up = Vector((1.0, 0.0, 0.0))
    x_axis = up.cross(z_axis).normalized()
    y_axis = z_axis.cross(x_axis).normalized()
    rot = cam_obj.matrix_world.to_3x3()
    rot.col[0] = x_axis
    rot.col[1] = y_axis
    rot.col[2] = z_axis
    cam_obj.rotation_euler = rot.to_euler()
    # Fit projected bbox with 8% margin
    xs = [(pt - c_vec).dot(x_axis) for pt in corners]
    ys = [(pt - c_vec).dot(y_axis) for pt in corners]
    w_proj = (max(xs) - min(xs)) * 1.12
    h_proj = (max(ys) - min(ys)) * 1.12
    cam_data.ortho_scale = max(w_proj, h_proj * aspect)

def _read_exr(path):
    img = bpy.data.images.load(path, check_existing=False)
    arr = np.empty(tile_w * tile_h * 4, dtype=np.float32)
    img.pixels.foreach_get(arr)
    bpy.data.images.remove(img)
    # Blender pixels are bottom-to-top -> flip vertically to standard top-to-bottom
    return arr.reshape((tile_h, tile_w, 4))[::-1, :, :]

full_w, full_h = tile_w * 2, tile_h * 2
uv_slot_full = np.zeros((full_h, full_w, 4), dtype=np.float32)
pos_full = np.zeros((full_h, full_w, 4), dtype=np.float32)
nrm_full = np.zeros((full_h, full_w, 4), dtype=np.float32)

modes = [
    ("uv_slot", uv_slot_full),
    ("world_pos", pos_full),
    ("world_nrm", nrm_full),
]

for mode, target_arr in modes:
    _build_mode_mats(mode)
    for idx, (vname, vdir, vup) in enumerate(views):
        _aim_ortho(vdir, vup)
        out_exr = os.path.join(tmp_dir, f"{mode}_{idx}.exr")
        sc.render.filepath = out_exr
        bpy.ops.render.render(write_still=True)
        tile = _read_exr(out_exr)
        r0 = (idx // 2) * tile_h
        c0 = (idx % 2) * tile_w
        target_arr[r0:r0 + tile_h, c0:c0 + tile_w, :] = tile
        try:
            os.remove(out_exr)
        except OSError:
            pass

# Pack compact quantized numpy arrays
alpha_hit = uv_slot_full[:, :, 3] > 0.5
slot_id = np.where(alpha_hit, np.rint(uv_slot_full[:, :, 2] * 65535.0), 0).astype(np.uint16)
u_q = np.where(alpha_hit, np.clip(np.rint(uv_slot_full[:, :, 0] * 65535.0), 0, 65535), 0).astype(np.uint16)
v_q = np.where(alpha_hit, np.clip(np.rint(uv_slot_full[:, :, 1] * 65535.0), 0, 65535), 0).astype(np.uint16)
pos_q = np.where(alpha_hit[:, :, None], np.clip(np.rint(pos_full[:, :, :3] * 65535.0), 0, 65535), 0).astype(np.uint16)
nrm_vec = np.clip(nrm_full[:, :, :3] * 2.0 - 1.0, -1.0, 1.0)
nrm_q = np.where(alpha_hit[:, :, None], np.rint(nrm_vec * 127.0), 0).astype(np.int8)

np.savez_compressed(
    os.path.join(tmp_dir, "raw_cache.npz"),
    slot_id=slot_id,
    u_q=u_q,
    v_q=v_q,
    pos_q=pos_q,
    nrm_q=nrm_q,
    bbox_min=np.array(min_v, dtype=np.float32),
    bbox_max=np.array(max_v, dtype=np.float32),
)

# Count visible pixels per slot
for s in slots_meta:
    s["visible_pixels"] = int(np.count_nonzero(slot_id == s["slot_id"]))

meta = {
    "schema_version": 1,
    "width": full_w,
    "height": full_h,
    "tile_width": tile_w,
    "tile_height": tile_h,
    "alternate": alternate,
    "views": [v[0] for v in views],
    "bbox_min": min_v,
    "bbox_max": max_v,
    "slots": slots_meta,
}
with open(os.path.join(tmp_dir, "raw_meta.json"), "w", encoding="utf-8") as f:
    json.dump(meta, f, ensure_ascii=False, indent=2)
'''


def _render_clay_and_slots(npz_data, meta, out_dir):
    slot_id = npz_data["slot_id"]
    nrm_q = npz_data["nrm_q"].astype(np.float32) / 127.0
    h, w = slot_id.shape
    hit = slot_id > 0

    # Dual-light matte studio clay shading purely from baked world normals
    key = np.array([0.48, 0.56, 0.67], dtype=np.float32)
    key /= np.linalg.norm(key)
    fill = np.array([-0.60, -0.45, 0.35], dtype=np.float32)
    fill /= np.linalg.norm(fill)

    nd_k = np.clip(np.sum(nrm_q * key[None, None, :], axis=2), 0.0, 1.0)
    nd_f = np.clip(np.sum(nrm_q * fill[None, None, :], axis=2), 0.0, 1.0)
    shade = np.clip(0.32 + 0.56 * nd_k + 0.16 * nd_f + 0.06 * (nrm_q[:, :, 2] * 0.5 + 0.5), 0.18, 0.98)

    clay = np.zeros((h, w, 3), dtype=np.uint8)
    clay[~hit] = (26, 32, 40)
    lvl = np.clip(np.rint(shade * 238.0), 38, 246).astype(np.uint8)
    clay[hit, 0] = lvl[hit]
    clay[hit, 1] = np.clip(lvl[hit].astype(np.int32) + 2, 0, 255).astype(np.uint8)
    clay[hit, 2] = np.clip(lvl[hit].astype(np.int32) + 5, 0, 255).astype(np.uint8)

    # Material slot flat color map
    max_sid = max([s["slot_id"] for s in meta["slots"]] + [1])
    lut = np.zeros((max_sid + 1, 3), dtype=np.uint8)
    lut[0] = (26, 32, 40)
    for s in meta["slots"]:
        rgb = _slot_color(s["slot_id"])
        s["swatch"] = _slot_hex(rgb)
        lut[s["slot_id"]] = rgb
    slots_rgb = lut[np.clip(slot_id, 0, max_sid)]
    # Modulate slightly with shade so 3D form remains readable on slots_4view.png
    slots_vis = slots_rgb.copy()
    mod = (0.55 + 0.45 * shade[:, :, None])
    slots_vis[hit] = np.clip(np.rint(slots_rgb[hit].astype(np.float32) * mod[hit]), 0, 255).astype(np.uint8)

    # Add subtle quadrant dividers & labels on copies (keep shade raw in npz for proof!)
    tw, th = meta["tile_width"], meta["tile_height"]
    clay_img = Image.fromarray(clay, "RGB")
    slots_img = Image.fromarray(slots_vis, "RGB")

    for img in (clay_img, slots_img):
        d = ImageDraw.Draw(img)
        d.line([(tw, 0), (tw, h)], fill=(60, 74, 88), width=2)
        d.line([(0, th), (w, th)], fill=(60, 74, 88), width=2)
        for idx, vname in enumerate(meta["views"]):
            x0 = (idx % 2) * tw + 12
            y0 = (idx // 2) * th + 10
            d.rectangle([x0 - 4, y0 - 2, x0 + len(vname) * 7 + 16, y0 + 18], fill=(12, 16, 22))
            d.text((x0 + 2, y0 + 2), vname, fill=(190, 232, 110))

    clay_p = os.path.join(out_dir, "clay_4view.png")
    slots_p = os.path.join(out_dir, "slots_4view.png")
    clay_img.save(clay_p, optimize=True)
    slots_img.save(slots_p, optimize=True)
    return shade, clay_p, slots_p


def build_lookup_cache(gltf_path, out_dir, tile_w=960, tile_h=540, alternate=False, blender_exe=None):
    t0 = time.time()
    env = wt_env.resolve_env(blender_exe=blender_exe)
    bexe = env["blender_exe"]
    if not bexe or not os.path.isfile(bexe):
        raise FileNotFoundError(f"Blender executable not found: {bexe!r}")
    if not os.path.isfile(gltf_path):
        raise FileNotFoundError(f"glTF file not found: {gltf_path!r}")

    os.makedirs(out_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wt_uvlk_") as td:
        worker_py = os.path.join(td, "worker.py")
        cfg_json = os.path.join(td, "cfg.json")
        Path(worker_py).write_text(_BLENDER_WORKER_CODE, encoding="utf-8")
        Path(cfg_json).write_text(json.dumps({
            "gltf_path": os.path.abspath(gltf_path),
            "tmp_dir": td,
            "tile_w": tile_w,
            "tile_h": tile_h,
            "alternate": bool(alternate),
        }), encoding="utf-8")

        proc = subprocess.run(
            [bexe, "--background", "--factory-startup", "--python", worker_py, "--", cfg_json],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "")[-1200:]
            raise RuntimeError(f"Blender lookup build failed (rc={proc.returncode}):\n{tail}")

        with np.load(os.path.join(td, "raw_cache.npz")) as raw_npz:
            meta = json.loads(Path(os.path.join(td, "raw_meta.json")).read_text(encoding="utf-8"))
            shade, clay_p, slots_p = _render_clay_and_slots(raw_npz, meta, out_dir)

            cache_npz_p = os.path.join(out_dir, "lookup_cache.npz")
            np.savez_compressed(
                cache_npz_p,
                slot_id=raw_npz["slot_id"],
                u_q=raw_npz["u_q"],
                v_q=raw_npz["v_q"],
                pos_q=raw_npz["pos_q"],
                nrm_q=raw_npz["nrm_q"],
                shade_q=np.clip(np.rint(shade * 255.0), 0, 255).astype(np.uint8),
                bbox_min=raw_npz["bbox_min"],
                bbox_max=raw_npz["bbox_max"],
            )
        meta["gltf_path"] = os.path.abspath(gltf_path)
        meta["elapsed_sec"] = round(time.time() - t0, 2)
        meta_p = os.path.join(out_dir, "cache_meta.json")
        Path(meta_p).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": True,
        "out_dir": os.path.abspath(out_dir),
        "width": meta["width"],
        "height": meta["height"],
        "slot_count": len(meta["slots"]),
        "visible_slots": [s for s in meta["slots"] if s.get("visible_pixels", 0) > 0],
        "clay_4view": clay_p,
        "slots_4view": slots_p,
        "cache_npz": cache_npz_p,
        "cache_meta": meta_p,
        "elapsed_sec": meta["elapsed_sec"],
    }


def _load_cache(cache_dir):
    meta_p = os.path.join(cache_dir, "cache_meta.json")
    npz_p = os.path.join(cache_dir, "lookup_cache.npz")
    if not (os.path.isfile(meta_p) and os.path.isfile(npz_p)):
        raise FileNotFoundError(f"Lookup cache incomplete in {cache_dir} (need cache_meta.json + lookup_cache.npz)")
    meta = json.loads(Path(meta_p).read_text(encoding="utf-8"))
    npz = np.load(npz_p)
    return meta, npz


def pick_points(cache_dir, points):
    """
    Reverse-lookup 4-view image pixel coordinates `X,Y` (or normalized `0.25,0.5`) to:
      - material slot ID & prefix
      - top-left UV + 2K/4K texture pixels
      - exact metric 3D world position [x, y, z] & normal [nx, ny, nz]
      - skin_spec.json projection center/dir hint
    """
    meta, npz = _load_cache(cache_dir)
    slot_id_arr = npz["slot_id"]
    u_q = npz["u_q"]
    v_q = npz["v_q"]
    pos_q = npz["pos_q"]
    nrm_q = npz["nrm_q"]
    bmin = npz["bbox_min"].astype(np.float64)
    bmax = npz["bbox_max"].astype(np.float64)
    h, w = slot_id_arr.shape
    tw, th = int(meta["tile_width"]), int(meta["tile_height"])
    slot_by_id = {int(s["slot_id"]): s for s in meta["slots"]}

    out = []
    for raw_pt in points:
        parts = str(raw_pt).strip().split(",")
        if len(parts) != 2:
            raise ValueError(f"Invalid point '{raw_pt}', expected X,Y")
        fx, fy = float(parts[0]), float(parts[1])
        if 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0 and ("." in parts[0] or "." in parts[1]):
            x = int(round(fx * (w - 1)))
            y = int(round(fy * (h - 1)))
        else:
            x, y = int(round(fx)), int(round(fy))
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError(f"Point ({x},{y}) out of bounds for {w}x{h}")

        view_idx = (y // th) * 2 + (x // tw)
        view_name = meta["views"][view_idx] if 0 <= view_idx < len(meta["views"]) else "unknown"
        sid = int(slot_id_arr[y, x])
        if sid <= 0:
            out.append({"point": [x, y], "view": view_name, "hit": False})
            continue

        u = float(u_q[y, x]) / 65535.0
        v = float(v_q[y, x]) / 65535.0
        p_norm = pos_q[y, x].astype(np.float64) / 65535.0
        wpos = bmin + p_norm * (bmax - bmin)
        nrm = nrm_q[y, x].astype(np.float64) / 127.0
        nlen = float(np.linalg.norm(nrm))
        if nlen > 1e-6:
            nrm = nrm / nlen

        sinfo = slot_by_id.get(sid, {})
        out.append({
            "point": [x, y],
            "view": view_name,
            "hit": True,
            "slot_id": sid,
            "material_name": sinfo.get("material_name", ""),
            "texture_prefix": sinfo.get("texture_prefix", ""),
            "swatch": sinfo.get("swatch", ""),
            "uv_top_left": [round(u, 5), round(v, 5)],
            "pixel_2k": [int(round(u * 2048)), int(round(v * 2048))],
            "pixel_4k": [int(round(u * 4096)), int(round(v * 4096))],
            "world_xyz": [round(float(wpos[0]), 4), round(float(wpos[1]), 4), round(float(wpos[2]), 4)],
            "world_normal": [round(float(nrm[0]), 4), round(float(nrm[1]), 4), round(float(nrm[2]), 4)],
            "skin_spec_hint": {
                "center": [round(float(wpos[0]), 3), round(float(wpos[1]), 3), round(float(wpos[2]), 3)],
                "proj_dir": _dominant_proj_dir(nrm),
            },
        })
    return out


def _load_texture_rgb(path):
    """Load PNG / JPG / TGA / classic DX9 A8R8G8B8 DDS (or Pillow-readable DDS) as HxWx3 uint8 RGB."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".dds":
        raw = open(path, "rb").read()
        if len(raw) >= 128 and raw[:4] == b"DDS ":
            height, width = struct.unpack_from("<2I", raw, 12)
            pfFlags, fourcc_b, bpp = struct.unpack_from("<I4sI", raw, 80)
            if (pfFlags & 0x40) and bpp == 32 and len(raw) >= 128 + width * height * 4:
                bgra = np.frombuffer(raw, dtype=np.uint8, count=width * height * 4, offset=128).reshape((height, width, 4))
                return bgra[:, :, [2, 1, 0]].copy()
    im = Image.open(path).convert("RGB")
    return np.array(im, dtype=np.uint8)


def _match_slots(selector, slots):
    sel = str(selector).strip()
    if sel.isdigit():
        sid = int(sel)
        return [s["slot_id"] for s in slots if int(s["slot_id"]) == sid]
    sel_l = sel.lower()
    exact = [s["slot_id"] for s in slots if s.get("texture_prefix", "").lower() == sel_l or s.get("texture_stem", "").lower() == sel_l]
    if exact:
        return exact
    return [
        s["slot_id"] for s in slots
        if sel_l in s.get("texture_prefix", "").lower()
        or sel_l in s.get("material_name", "").lower()
    ]


def proof_textures(cache_dir, pairs=None, auto_dir=None, out_path=None):
    """
    Sub-second pure NumPy RGB proof: maps one or more PNG/TGA/DDS textures onto the cached
    4-view clay render via per-pixel (slot_id, u, v) lookup.
    """
    t0 = time.time()
    meta, npz = _load_cache(cache_dir)
    slot_id_arr = npz["slot_id"]
    u_q = npz["u_q"]
    v_q = npz["v_q"]
    shade = npz["shade_q"].astype(np.float32) / 255.0
    h, w = slot_id_arr.shape
    hit = slot_id_arr > 0

    bindings = []
    if pairs:
        for p in pairs:
            if "=" not in p:
                raise ValueError(f"Expected SLOT=FILE, got: {p}")
            sel, fpath = p.split("=", 1)
            bindings.append((sel.strip(), fpath.strip()))

    if auto_dir and os.path.isdir(auto_dir):
        # Auto-match *_c.png / *_c.dds / *_a.dds in auto_dir against cached slot texture_prefix
        cands = {}
        for fn in sorted(os.listdir(auto_dir)):
            fl = fn.lower()
            if not fl.endswith((".png", ".dds", ".tga")):
                continue
            if any(x in fl for x in ("_n.", "_ao.", "_mask", "_msk", "_conflict", "6view", "closeup")):
                continue
            stem = _strip_tex_prefix(fn)
            if stem and (stem not in cands or fl.endswith(".dds")):
                cands[stem] = os.path.join(auto_dir, fn)
        matched_prefixes = set()
        for s in meta["slots"]:
            pre = s.get("texture_prefix", "").lower()
            if not pre or pre in matched_prefixes:
                continue
            if pre in cands:
                bindings.append((pre, cands[pre]))
                matched_prefixes.add(pre)

    if not bindings:
        raise ValueError("No texture bindings provided (pass SLOT=FILE pairs or --auto-dir)")

    # Base clay image
    out_rgb = np.zeros((h, w, 3), dtype=np.uint8)
    out_rgb[~hit] = (26, 32, 40)
    lvl = np.clip(np.rint(shade * 238.0), 38, 246).astype(np.uint8)
    out_rgb[hit, 0] = lvl[hit]
    out_rgb[hit, 1] = np.clip(lvl[hit].astype(np.int32) + 2, 0, 255).astype(np.uint8)
    out_rgb[hit, 2] = np.clip(lvl[hit].astype(np.int32) + 5, 0, 255).astype(np.uint8)

    applied = []
    # Neutral balanced lighting factor so texture colors stay accurate while showing 3D form
    light_mod = (0.42 + 0.68 * shade)[:, :, None]

    for sel, fpath in bindings:
        if not os.path.isfile(fpath):
            raise FileNotFoundError(f"Texture file not found: {fpath}")
        sids = _match_slots(sel, meta["slots"])
        if not sids:
            continue
        tex = _load_texture_rgb(fpath)
        th_t, tw_t = tex.shape[:2]
        mask = np.isin(slot_id_arr, sids)
        px_cnt = int(np.count_nonzero(mask))
        if px_cnt == 0:
            applied.append({"selector": sel, "file": os.path.basename(fpath), "slots": sids, "pixels": 0})
            continue
        ys, xs = np.nonzero(mask)
        tx = np.minimum((u_q[ys, xs].astype(np.uint32) * tw_t) >> 16, tw_t - 1)
        ty = np.minimum((v_q[ys, xs].astype(np.uint32) * th_t) >> 16, th_t - 1)
        sampled = tex[ty, tx].astype(np.float32) * light_mod[ys, xs, :]
        out_rgb[ys, xs] = np.clip(np.rint(sampled), 0, 255).astype(np.uint8)
        applied.append({
            "selector": sel,
            "file": os.path.basename(fpath),
            "tex_size": [tw_t, th_t],
            "slots": sids,
            "pixels": px_cnt,
        })

    if not out_path:
        out_path = os.path.join(cache_dir, "proof_4view.png")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    im = Image.fromarray(out_rgb, "RGB")
    tw, th = int(meta["tile_width"]), int(meta["tile_height"])
    d = ImageDraw.Draw(im)
    d.line([(tw, 0), (tw, h)], fill=(60, 74, 88), width=2)
    d.line([(0, th), (w, th)], fill=(60, 74, 88), width=2)
    elapsed_ms = int(round((time.time() - t0) * 1000))
    for idx, vname in enumerate(meta["views"]):
        x0 = (idx % 2) * tw + 12
        y0 = (idx // 2) * th + 10
        d.rectangle([x0 - 4, y0 - 2, x0 + len(vname) * 7 + 16, y0 + 18], fill=(12, 16, 22))
        d.text((x0 + 2, y0 + 2), vname, fill=(190, 232, 110))
    badge = f"PROOF (RGB lookup, {elapsed_ms} ms)"
    d.rectangle([w - len(badge) * 7 - 24, 8, w - 8, 28], fill=(12, 16, 22))
    d.text((w - len(badge) * 7 - 16, 12), badge, fill=(158, 228, 46))
    im.save(out_path, optimize=True)

    return {
        "ok": True,
        "proof_png": os.path.abspath(out_path),
        "elapsed_ms": elapsed_ms,
        "applied": applied,
        "note": "Fast RGB registration proof only (no PBR metallic/roughness/normal). Use render_wt_6view.py for final Cycles PBR preview.",
    }


def _cli():
    ap = argparse.ArgumentParser(
        description="Build 4-view pixel<->UV/3D lookup cache, reverse-pick 3D/UV coords, and run sub-second RGB proofs."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_b = sub.add_parser("build", help="Bake 4-view lookup cache from an unpacked glTF")
    p_b.add_argument("--gltf", required=True, help="Path to unpacked vehicle .gltf")
    p_b.add_argument("--out", required=True, help="Output cache directory")
    p_b.add_argument("--tile-w", type=int, default=960)
    p_b.add_argument("--tile-h", type=int, default=540)
    p_b.add_argument("--alternate", action="store_true", help="Alternate views (rear-right, belly, head-on, tail-on)")
    p_b.add_argument("--blender-exe", default=None)
    p_b.add_argument("--json", action="store_true")

    p_p = sub.add_parser("pick", help="Reverse-lookup pixel X,Y (or normalized 0..1) to slot, UV, and 3D world coords")
    p_p.add_argument("cache_dir", help="Directory containing lookup_cache.npz")
    p_p.add_argument("points", nargs="+", help="One or more X,Y pixel coordinates")
    p_p.add_argument("--json", action="store_true")

    p_r = sub.add_parser("proof", help="Sub-second RGB proof mapping PNG/TGA/DDS back onto 4-view clay")
    p_r.add_argument("cache_dir", help="Directory containing lookup_cache.npz")
    p_r.add_argument("bindings", nargs="*", help="SLOT=FILE bindings (slot index or texture prefix)")
    p_r.add_argument("--auto-dir", default=None, help="Directory of *_c.png or *_c.dds to auto-match against cached slots")
    p_r.add_argument("--out", default=None, help="Output proof PNG path")
    p_r.add_argument("--json", action="store_true")

    args = ap.parse_args()
    if args.cmd == "build":
        res = build_lookup_cache(
            args.gltf, args.out, tile_w=args.tile_w, tile_h=args.tile_h,
            alternate=args.alternate, blender_exe=args.blender_exe,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "pick":
        res = pick_points(args.cache_dir, args.points)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "proof":
        res = proof_textures(args.cache_dir, pairs=args.bindings, auto_dir=args.auto_dir, out_path=args.out)
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
