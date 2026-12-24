"""
Unified War Thunder Vehicle 3D Preprocessor & Diagnostic Engine (prep_wt_vehicle.py).

Single-command pipeline for any War Thunder ground or air vehicle:
  1. Unpacks LOD 0 glTF + clean raw PNG textures via wt-unpack (supports progressive prefix fallback for aircraft .grp)
  2. Auto-detects or parses official UserSkins/template_<unit>/<unit>.blk to capture exact game texture names & stores
  3. Imports into Blender, detects world bbox/axes, groups ALL material slots by texture prefix
     - Ground: auto-identifies body / turret / gun + wheel axle clustering
     - Air: excludes glass/canopy/cockpit/flame/pilot, auto-identifies primary airframe + real _c/_a suffix + pylons
  4. Renders a vehicle-type-specific 4-view reference sheet (air includes Top Planform + Bottom Belly with belly light)
  5. Runs pixel-exact UV mirror overlap diagnostics (lfull/rfull + air top/bottom & tail overlap)
  6. Pre-bakes 4K/2K Cycles GPU 3D AO, edge-wear, and for aircraft: 6-zone masks (top/bottom/tail L+R/side L+R)
     + mechanical interior/nozzle protection mask (air_mech_protect.png)
  7. Emits vehicle_profile.json for downstream paint/bake/render scripts

Outer usage:
  python prep_wt_vehicle.py --unit f_2a --model f_2a --vehicle-type air [--template-dir <DIR>] [--skip-ao]
  python prep_wt_vehicle.py --unit it_freccia --model freccia --vehicle-type ground
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def _find_grp_archive(game_dir, unit_id, vehicle_type):
    content_dir = os.path.join(game_dir, "content")
    folders = ["tanks"] if vehicle_type == "ground" else ["aircrafts", "heliaircrafts"]
    # Build progressive fallback tokens: e.g. saab_jas39c_thailand -> saab_jas39c -> saab_jas39
    parts = unit_id.split("_")
    stems = [unit_id]
    for k in range(len(parts) - 1, 0, -1):
        cand = "_".join(parts[:k])
        if len(cand) >= 3 and cand not in stems:
            stems.append(cand)

    for folder in folders:
        for stem in stems:
            hits = glob.glob(os.path.join(content_dir, "**", folder, f"{stem}.grp"), recursive=True)
            if hits:
                return hits[0]
        for stem in stems:
            hits = glob.glob(os.path.join(content_dir, "**", folder, f"*{stem}*.grp"), recursive=True)
            # Exclude logic/xray auxiliary archives
            hits = [h for h in hits if not any(ex in os.path.basename(h).lower() for ex in ("_logic", "_xray"))]
            if hits:
                return sorted(hits, key=lambda p: len(os.path.basename(p)))[0]

    # Global fallback
    for stem in stems:
        hits = glob.glob(os.path.join(content_dir, "**", f"*{stem}*.grp"), recursive=True)
        hits = [h for h in hits if not any(ex in os.path.basename(h).lower() for ex in ("_logic", "_xray"))]
        if hits:
            return sorted(hits, key=lambda p: len(os.path.basename(p)))[0]
    return None


def _run_outer(args):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env
    from wt_skin_toolkit import parse_template_blk

    env = resolve_env(
        game_dir=args.game_dir,
        work_dir=args.work_dir,
        blender_exe=args.blender_exe,
        wt_unpack_exe=args.wt_unpack_exe,
    )
    game_dir = env["game_dir"]
    work_dir = env["work_dir"]
    blender_exe = env["blender_exe"]
    wt_unpack = env["wt_unpack_exe"]

    if not game_dir or not os.path.isdir(game_dir):
        raise SystemExit("ERROR: War Thunder game_dir not found. Run wt_env.py --doctor or pass --game-dir.")
    if not blender_exe or not os.path.isfile(blender_exe):
        raise SystemExit("ERROR: Blender executable not found. Pass --blender-exe or set WT_BLENDER_EXE.")

    unit_id = args.unit
    model_name = args.model or unit_id
    model_dir = Path(work_dir) / "models" / unit_id
    raw_dir = Path(work_dir) / "raw_textures" / unit_id
    bake_dir = Path(work_dir) / "renders" / f"{unit_id}_bake"
    model_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    bake_dir.mkdir(parents=True, exist_ok=True)

    # Auto-detect official template_<unit_id> directory if present in UserSkins
    template_info = None
    tpl_dir = args.template_dir
    if not tpl_dir and env.get("userskins_dir"):
        auto_tpl = Path(env["userskins_dir"]) / f"template_{unit_id}"
        if auto_tpl.is_dir():
            tpl_dir = str(auto_tpl)
    if tpl_dir and os.path.isdir(tpl_dir):
        blk_cand = Path(tpl_dir) / f"{unit_id}.blk"
        if not blk_cand.is_file():
            blks = sorted(Path(tpl_dir).glob("*.blk"))
            blk_cand = blks[0] if blks else None
        if blk_cand and blk_cand.is_file():
            template_info = parse_template_blk(str(blk_cand))
            print(f"PARSED OFFICIAL TEMPLATE BLK: {blk_cand.name} "
                  f"(prefix={template_info['airframe_from_prefix']}, suffix=_{template_info['albedo_suffix']}, stores={len(template_info['store_prefixes'])})")

    gltf_path = model_dir / f"{model_name}.gltf"
    if not args.skip_unpack:
        if not wt_unpack or not os.path.isfile(wt_unpack):
            raise SystemExit("ERROR: wt-unpack binary not found. Pass --wt-unpack-exe or --skip-unpack.")
        grp_path = _find_grp_archive(game_dir, unit_id, args.vehicle_type)
        if not grp_path:
            raise SystemExit(f"ERROR: No .grp archive matching '{unit_id}' found under {game_dir}\\content")
        print(f"UNPACKING: {grp_path} -> model='{model_name}'")
        cmd = [wt_unpack, "model", "--game", game_dir, "--lod", str(args.lod), "-o", str(model_dir), grp_path, model_name]
        res = subprocess.run(cmd, check=False)
        if res.returncode != 0:
            raise SystemExit(f"ERROR: wt-unpack failed with code {res.returncode}")

        for png in model_dir.glob("*.png"):
            shutil.copy2(png, raw_dir / png.name)
        print(f"ARCHIVED RAW TEXTURES -> {raw_dir}")

    if not gltf_path.is_file():
        gltfs = list(model_dir.glob("*.gltf"))
        if not gltfs:
            raise SystemExit(f"ERROR: No .gltf file found in {model_dir}")
        gltf_path = gltfs[0]

    profile_json = model_dir / "vehicle_profile.json"
    tpl_json = model_dir / "_template_blk_parsed.json"
    if template_info is not None:
        tpl_json.write_text(json.dumps(template_info, ensure_ascii=False, indent=2), encoding="utf-8")

    b_cmd = [
        blender_exe, "-b", "--python", str(Path(__file__).resolve()), "--",
        "--blender-inner",
        "--unit", unit_id,
        "--vehicle-type", args.vehicle_type,
        "--gltf", str(gltf_path),
        "--out-dir", str(bake_dir),
        "--profile", str(profile_json),
        "--ao-samples", str(args.ao_samples),
    ]
    if template_info is not None:
        b_cmd.extend(["--template-json", str(tpl_json)])
    if args.skip_ao:
        b_cmd.append("--skip-ao")

    print("LAUNCHING BLENDER 3D DIAGNOSTIC & PRE-BAKE...")
    res = subprocess.run(b_cmd, check=False)
    if res.returncode != 0:
        raise SystemExit(f"ERROR: Blender inner stage exited with code {res.returncode}")
    print(f"PREP_COMPLETE :: profile={profile_json}")


def _run_blender_inner(args):
    import bpy
    import bmesh
    import numpy as np
    from mathutils import Vector
    from PIL import Image

    gltf_path = args.gltf
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    base_blend = str(Path(gltf_path).with_name(f"{Path(gltf_path).stem}_base.blend"))
    is_air = (args.vehicle_type == "air")

    template_info = None
    if args.template_json and os.path.isfile(args.template_json):
        template_info = json.loads(Path(args.template_json).read_text(encoding="utf-8"))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=gltf_path)

    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    gpu_backend = 'CPU'
    try:
        prefs = bpy.context.preferences.addons['cycles'].preferences
        prefs.refresh_devices()
        for backend in ('OPTIX', 'CUDA', 'HIP', 'METAL'):
            try:
                prefs.compute_device_type = backend
                prefs.get_devices()
                devs = [d for d in prefs.devices if d.type == backend]
                if devs:
                    for d in prefs.devices:
                        d.use = (d.type == backend)
                    scene.cycles.device = 'GPU'
                    gpu_backend = backend
                    break
            except Exception:
                pass
    except Exception:
        scene.cycles.device = 'CPU'

    meshes = [o for o in bpy.data.objects if o.type == 'MESH']
    if not meshes:
        raise SystemExit("ERROR: Imported glTF contains no mesh objects.")
    main_obj = max(meshes, key=lambda o: len(o.data.polygons))
    mw = main_obj.matrix_world
    m3 = mw.to_3x3()

    all_pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
    mn = Vector((min(p.x for p in all_pts), min(p.y for p in all_pts), min(p.z for p in all_pts)))
    mx = Vector((max(p.x for p in all_pts), max(p.y for p in all_pts), max(p.z for p in all_pts)))
    sz = mx - mn
    center = (mn + mx) * 0.5

    cam_data = bpy.data.cameras.new("Camera")
    cam_data.lens = 46
    cam_obj = bpy.data.objects.new("Camera", cam_data)
    bpy.context.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    world = bpy.data.worlds.new("World")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.30, 0.34, 0.42, 1.0)
        bg.inputs[1].default_value = 1.7

    bpy.ops.wm.save_as_mainfile(filepath=base_blend)

    # 1. Material slot grouping & real albedo suffix detection (_c vs _a)
    slot_groups = {}
    slot_suffixes = {}
    slot_details = []
    mat_stats = {}
    for p in main_obj.data.polygons:
        mi = p.material_index
        c = mw @ p.center
        if mi not in mat_stats:
            mat_stats[mi] = [0, c.x, c.x, c.y, c.y, c.z, c.z]
        s = mat_stats[mi]
        s[0] += 1
        if c.x < s[1]: s[1] = c.x
        if c.x > s[2]: s[2] = c.x
        if c.y < s[3]: s[3] = c.y
        if c.y > s[4]: s[4] = c.y
        if c.z < s[5]: s[5] = c.z
        if c.z > s[6]: s[6] = c.z

    for mi, s in sorted(mat_stats.items()):
        m = main_obj.material_slots[mi].material if mi < len(main_obj.material_slots) else None
        texs = [n.image.name for n in m.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image] if (m and m.use_nodes) else []
        raw_pref = texs[0].split("__")[0] if texs else "untextured"
        raw_pref = re.sub(r'\.png$', '', raw_pref, flags=re.IGNORECASE)
        suf = "c"
        if raw_pref.lower().endswith("_c"):
            base_key, suf = raw_pref[:-2], "c"
        elif raw_pref.lower().endswith("_a"):
            base_key, suf = raw_pref[:-2], "a"
        else:
            base_key = raw_pref
        slot_groups.setdefault(base_key, []).append(mi)
        slot_suffixes[base_key] = suf
        slot_details.append({
            "slot": mi,
            "material": m.name if m else None,
            "prefix": base_key,
            "albedo_suffix": suf,
            "faces": s[0],
            "bbox": {
                "x": [round(s[1], 3), round(s[2], 3)],
                "y": [round(s[3], 3), round(s[4], 3)],
                "z": [round(s[5], 3), round(s[6], 3)],
            },
            "textures": texs[:3],
        })

    # Vehicle-type-aware primary group selection
    air_exclude_kw = (
        "glass", "canopy", "cockpit", "pilot", "flame", "afterburner", "exhaust_fire",
        "hud", "mfd", "optic", "net_", "decal", "inside", "interior", "untextured", "dmg"
    )
    ground_exclude_kw = ("net_", "glass", "optic", "rifled", "mg_34", "mg_42", "browning", "untextured")

    def _find_ground_group(keywords, fallback_idx=None):
        best_k, best_faces = None, -1
        for k, slots in slot_groups.items():
            kl = k.lower()
            if any(w in kl for w in keywords) and not any(ex in kl for ex in ground_exclude_kw):
                fsum = sum(mat_stats[si][0] for si in slots if si in mat_stats)
                if fsum > best_faces:
                    best_k, best_faces = k, fsum
        if best_k:
            return best_k, slot_groups[best_k]
        if fallback_idx is not None:
            return f"slot_{fallback_idx}", [fallback_idx]
        return None, []

    secondary_air_groups = {}
    ground_addon_groups = {}
    ground_accessory_groups = {}
    alpha_sensitive_groups = {}

    if is_air:
        store_kw = ("pylon", "drop_tank", "missile", "pod", "launcher", "bomb", "rocket")
        best_k, best_faces = None, -1
        for k, slots in slot_groups.items():
            kl = k.lower()
            if any(ex in kl for ex in air_exclude_kw):
                continue
            fsum = sum(mat_stats[si][0] for si in slots if si in mat_stats)
            if any(sk in kl for sk in store_kw):
                secondary_air_groups[k] = {"slots": slots, "faces": fsum, "albedo_suffix": slot_suffixes.get(k, "c")}
                continue
            if fsum > best_faces:
                best_k, best_faces = k, fsum
        if best_k is None:
            best_k = max(slot_groups.keys(), key=lambda k: sum(mat_stats[si][0] for si in slot_groups[k] if si in mat_stats))
        body_key, body_slots = best_k, slot_groups[best_k]
        turret_key, turret_slots = None, []
        gun_key, gun_slots = None, []
    else:
        body_key, body_slots = _find_ground_group(["body", "hull", "fuselage"], fallback_idx=0)
        turret_key, turret_slots = _find_ground_group(["turret"])
        gun_key, gun_slots = _find_ground_group(["gun", "cannon"])

        primary_keys = {body_key, turret_key, gun_key}
        acc_kw = ("bag_", "bag_roll", "water_barrel", "gas_jerrycan", "ammo_box", "mg_browning", "mg_m240",
                  "mg_l37", "mg_mount", "phys_track", "attch_", "smooth_barrel")
        alpha_kw = ("net_", "optic_glass", "glass")
        for k, slots in slot_groups.items():
            if k in primary_keys or k == "untextured":
                continue
            kl = k.lower()
            fsum = sum(mat_stats[si][0] for si in slots if si in mat_stats)
            if any(ak in kl for ak in alpha_kw):
                alpha_sensitive_groups[k] = {"slots": slots, "faces": fsum}
            elif any(ak in kl for ak in acc_kw):
                ground_accessory_groups[k] = {"slots": slots, "faces": fsum}
            else:
                # Additional armor packages: *_add, *_trophy, *_sep*, *_era*, *_blade*, secondary *_turret*, *_mg*
                ground_addon_groups[k] = {"slots": slots, "faces": fsum}

    body_suffix = (template_info["albedo_suffix"] if template_info else slot_suffixes.get(body_key, "c"))

    # 2. Vehicle-type-specific 4-view reference render
    scene.cycles.samples = 16
    scene.cycles.use_denoising = True
    scene.render.resolution_x = 960
    scene.render.resolution_y = 540
    scene.view_settings.view_transform = 'AgX'

    dist = max(sz.x, sz.y, sz.z) * (1.22 if is_air else 1.15)
    def aim(pos, tgt):
        cam_obj.location = Vector(pos)
        cam_obj.rotation_euler = (Vector(tgt) - Vector(pos)).to_track_quat('-Z', 'Y').to_euler()

    if is_air:
        # Add belly fill light so bottom-view inspection is crisp and readable
        ld = bpy.data.lights.new("PrepBellyFill", type='AREA')
        ld.energy = 1800
        ld.size = max(sz.x, sz.y) * 0.9
        lo = bpy.data.objects.new("PrepBellyFill", ld)
        bpy.context.collection.objects.link(lo)
        lo.location = center + Vector((0.0, 0.0, -dist * 0.85))
        lo.rotation_euler = (center - lo.location).to_track_quat('-Z', 'Y').to_euler()

        ref_views = [
            ("ref_01_front_left.png",   center + Vector((dist * 0.68,  dist * 0.56, dist * 0.24))),
            ("ref_02_left_profile.png", center + Vector((0.0,          dist * 0.96, dist * 0.04))),
            ("ref_03_top_planform.png", center + Vector((0.0,         -0.01,        dist * 1.18))),
            ("ref_04_bottom_belly.png", center + Vector((0.0,         -0.01,       -dist * 1.18))),
        ]
    else:
        ref_views = [
            ("ref_01_front_left.png", center + Vector((dist * 0.68,  dist * 0.56, dist * 0.22))),
            ("ref_02_left_side.png",  center + Vector((0.0,          dist * 0.92, dist * 0.04))),
            ("ref_03_rear.png",       center + Vector((-dist * 0.72, dist * 0.12, dist * 0.22))),
            ("ref_04_top.png",        center + Vector((0.0,         -0.01,        dist * 1.15))),
        ]

    grid = Image.new('RGB', (960 * 2, 540 * 2), (20, 24, 32))
    for idx, (fn, pos) in enumerate(ref_views):
        aim(pos, center)
        p = str(out_dir / fn)
        scene.render.filepath = p
        bpy.ops.render.render(write_still=True)
        grid.paste(Image.open(p).convert('RGB'), ((idx % 2) * 960, (idx // 2) * 540))
    grid.save(str(out_dir / "raw_4view.png"))

    # 3. Auto-detect wheel axle centers (ground vehicles only)
    wheel_info = []
    if not is_air and body_slots:
        bm = bmesh.new()
        bm.from_mesh(main_obj.data)
        body_set = set(body_slots)
        y_half = max(abs(mn.y), abs(mx.y))
        low_pts = []
        for f in bm.faces:
            if f.material_index not in body_set:
                continue
            c = mw @ f.calc_center_median()
            if c.y > y_half * 0.65 and c.z < mn.z + min(0.75, sz.z * 0.30):
                low_pts.append((c.x, c.y, c.z))
        bm.free()

        if len(low_pts) > 200:
            arr = np.array(low_pts, dtype=np.float32)
            xs_sorted = np.sort(arr[:, 0])
            gaps = np.where(np.diff(xs_sorted) > 0.22)[0]
            bounds = [xs_sorted[0] - 0.05] + [(xs_sorted[g] + xs_sorted[g + 1]) * 0.5 for g in gaps] + [xs_sorted[-1] + 0.05]
            for i in range(len(bounds) - 1):
                sub = arr[(arr[:, 0] >= bounds[i]) & (arr[:, 0] < bounds[i + 1])]
                if len(sub) < 80:
                    continue
                xc = float(0.5 * (sub[:, 0].min() + sub[:, 0].max()))
                r_est = float(0.5 * (sub[:, 0].max() - sub[:, 0].min()))
                zmin = float(sub[:, 2].min())
                zc = zmin + r_est
                if 0.22 <= r_est <= 0.85:
                    wheel_info.append({
                        "index": len(wheel_info),
                        "xc": round(xc, 4),
                        "zc": round(zc, 4),
                        "r_tire": round(r_est, 4),
                        "z_top": round(zc + r_est, 4),
                    })

    # 4. Bake helper for UV overlap, 4K AO/Edge, and Aircraft 6-Zone Masks
    main_obj.hide_render = True
    scene.view_settings.view_transform = 'Standard'
    scene.render.bake.use_pass_direct = False
    scene.render.bake.use_pass_indirect = False
    scene.render.bake.use_pass_color = True

    def create_submesh(name, mat_set, pred=None):
        dup_mesh = main_obj.data.copy()
        dup_obj = bpy.data.objects.new(name, dup_mesh)
        dup_obj.matrix_world = main_obj.matrix_world.copy()
        bpy.context.collection.objects.link(dup_obj)
        bm2 = bmesh.new()
        bm2.from_mesh(dup_mesh)
        to_del = []
        for f in bm2.faces:
            if f.material_index not in mat_set:
                to_del.append(f)
                continue
            if pred is not None:
                c = mw @ f.calc_center_median()
                n = (m3 @ f.normal).normalized()
                if not pred(c, n):
                    to_del.append(f)
        bmesh.ops.delete(bm2, geom=to_del, context='FACES')
        bm2.to_mesh(dup_mesh)
        bm2.free()
        return dup_obj

    def bake_emit(dup_obj, builder, w, h, out_png, samples=1, margin=10, is_gray=False):
        if len(dup_obj.data.polygons) == 0:
            bpy.data.objects.remove(dup_obj, do_unlink=True)
            return False
        scene.cycles.samples = samples
        scene.cycles.use_denoising = False
        scene.render.bake.margin = margin
        mat = bpy.data.materials.new(dup_obj.name + "_m")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new('ShaderNodeOutputMaterial')
        em = nt.nodes.new('ShaderNodeEmission')
        nt.links.new(em.outputs['Emission'], out.inputs['Surface'])
        nt.links.new(builder(nt), em.inputs['Color'])

        img = bpy.data.images.new(dup_obj.name + "_i", width=w, height=h, alpha=False)
        img.colorspace_settings.name = 'Non-Color' if is_gray else 'sRGB'
        tex = nt.nodes.new('ShaderNodeTexImage')
        tex.image = img
        nt.nodes.active = tex

        dup_obj.data.materials.clear()
        dup_obj.data.materials.append(mat)
        for p in dup_obj.data.polygons:
            p.material_index = 0

        bpy.ops.object.select_all(action='DESELECT')
        dup_obj.select_set(True)
        bpy.context.view_layer.objects.active = dup_obj
        bpy.ops.object.bake(type='EMIT')

        img.filepath_raw = str(out_png)
        img.file_format = 'PNG'
        img.save()
        bpy.data.objects.remove(dup_obj, do_unlink=True)
        bpy.data.images.remove(img)
        return True

    def white_b(nt):
        rgb = nt.nodes.new('ShaderNodeRGB')
        rgb.outputs['Color'].default_value = (1.0, 1.0, 1.0, 1.0)
        return rgb.outputs['Color']

    def ao_b(nt):
        ao = nt.nodes.new('ShaderNodeAmbientOcclusion')
        ao.samples = 16
        ao.inputs['Distance'].default_value = 0.85 if is_air else 0.55
        return ao.outputs['Color']

    def edge_b(nt):
        geo = nt.nodes.new('ShaderNodeNewGeometry')
        ramp = nt.nodes.new('ShaderNodeValToRGB')
        ramp.color_ramp.elements[0].position = 0.515
        ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
        ramp.color_ramp.elements[1].position = 0.62
        ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
        nt.links.new(geo.outputs['Pointiness'], ramp.inputs['Fac'])
        return ramp.outputs['Color']

    def _measure_overlap(pa, pb):
        a = np.array(Image.open(pa).convert('L')) > 127
        b = np.array(Image.open(pb).convert('L')) > 127
        ov = int((a & b).sum())
        return {
            "a_px": int(a.sum()),
            "b_px": int(b.sum()),
            "overlap_px": ov,
            "overlap_pct": round(100.0 * ov / max(1, min(int(a.sum()), int(b.sum()))), 2),
        }

    uv_overlap = {}
    air_zone_masks = {}

    if body_slots:
        bset = set(body_slots)
        p_l = out_dir / "body_lfull.png"
        p_r = out_dir / "body_rfull.png"
        ok_l = bake_emit(create_submesh("b_lf", bset, lambda c, n: c.y > 0.25), white_b, 2048, 2048, p_l, margin=4, is_gray=True)
        ok_r = bake_emit(create_submesh("b_rf", bset, lambda c, n: c.y < -0.25), white_b, 2048, 2048, p_r, margin=4, is_gray=True)
        if ok_l and ok_r:
            uv_overlap["left_vs_right"] = _measure_overlap(p_l, p_r)

        if is_air:
            # Aircraft 6-zone geometric masks (Top Planform, Bottom Belly, Vertical Tail L/R, Fuselage Side L/R)
            tail_x_cut = mn.x + sz.x * 0.34
            tail_z_cut = center.z + sz.z * 0.08
            air_preds = {
                "air_top":    lambda c, n: n.z > 0.35,
                "air_bottom": lambda c, n: n.z < -0.35,
                "air_tail_l": lambda c, n: (c.x < tail_x_cut) and (c.z > tail_z_cut) and (n.y > 0.45),
                "air_tail_r": lambda c, n: (c.x < tail_x_cut) and (c.z > tail_z_cut) and (n.y < -0.45),
                "air_side_l": lambda c, n: (c.x >= tail_x_cut) and (n.y > 0.50) and (abs(n.z) < 0.65),
                "air_side_r": lambda c, n: (c.x >= tail_x_cut) and (n.y < -0.50) and (abs(n.z) < 0.65),
            }
            for zname, pred in air_preds.items():
                zp = out_dir / f"{zname}_msk.png"
                if bake_emit(create_submesh(f"m_{zname}", bset, pred), white_b, 2048, 2048, zp, margin=4, is_gray=True):
                    air_zone_masks[zname] = str(zp)

            if "air_top" in air_zone_masks and "air_bottom" in air_zone_masks:
                uv_overlap["top_vs_bottom"] = _measure_overlap(air_zone_masks["air_top"], air_zone_masks["air_bottom"])
            if "air_tail_l" in air_zone_masks and "air_tail_r" in air_zone_masks:
                uv_overlap["tail_left_vs_right"] = _measure_overlap(air_zone_masks["air_tail_l"], air_zone_masks["air_tail_r"])

            # Rear engine nozzle geometric mask (back 12% near fuselage centerline)
            nozzle_x = mn.x + sz.x * 0.11
            nozzle_y = max(1.1, sz.y * 0.16)
            p_noz = out_dir / "air_nozzle_msk.png"
            if bake_emit(create_submesh("m_noz", bset, lambda c, n: (c.x < nozzle_x) and (abs(c.y) < nozzle_y) and (c.z < center.z + sz.z * 0.22)),
                         white_b, 2048, 2048, p_noz, margin=4, is_gray=True):
                air_zone_masks["air_nozzle"] = str(p_noz)

        if not args.skip_ao:
            ao_path = out_dir / "body_3d_ao.png"
            bake_emit(create_submesh("b_ao", bset), ao_b, 4096, 4096, ao_path, samples=args.ao_samples, margin=12, is_gray=True)
            bake_emit(create_submesh("b_ed", bset), edge_b, 4096, 4096, out_dir / "body_edge.png", samples=1, margin=8, is_gray=True)

            if is_air and ao_path.is_file():
                # Build mechanical interior/bay + nozzle protection mask from deep occluded 3D AO (<0.26) + nozzle zone
                ao_arr = np.array(Image.open(ao_path).convert('L'), dtype=np.float32) / 255.0
                deep_bay = np.clip((0.28 - ao_arr) / 0.16, 0.0, 1.0)
                if "air_nozzle" in air_zone_masks:
                    noz_arr = np.array(Image.open(air_zone_masks["air_nozzle"]).convert('L').resize((4096, 4096), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                    mech = np.clip(np.maximum(deep_bay, noz_arr), 0.0, 1.0)
                else:
                    mech = deep_bay
                p_mech = out_dir / "air_mech_protect.png"
                Image.fromarray(np.clip(mech * 255.0, 0, 255).astype(np.uint8), 'L').save(str(p_mech))
                air_zone_masks["air_mech_protect"] = str(p_mech)

    def _aspect_bake_size(slots_list, max_w=4096):
        """Auto-match native texture aspect ratio (1:1 -> 4096x4096 for M1A2 turrets/addons, 2:1 -> 4096x2048 for T-80/Freccia)."""
        for si in slots_list:
            m = main_obj.material_slots[si].material if si < len(main_obj.material_slots) else None
            if m and m.use_nodes:
                for n in m.node_tree.nodes:
                    if n.type == 'TEX_IMAGE' and n.image and n.image.size[0] > 0 and n.image.size[1] > 0:
                        w0, h0 = n.image.size[0], n.image.size[1]
                        if w0 >= h0 * 1.6:
                            return (max_w, max_w // 2)
                        elif h0 >= w0 * 1.6:
                            return (max_w // 2, max_w)
                        return (max_w, max_w)
        return (max_w, max_w)

    if turret_slots and not args.skip_ao:
        tset = set(turret_slots)
        tw, th = _aspect_bake_size(turret_slots, max_w=4096)
        bake_emit(create_submesh("t_ao", tset), ao_b, tw, th, out_dir / "turret_3d_ao.png", samples=args.ao_samples, margin=12, is_gray=True)
        bake_emit(create_submesh("t_ed", tset), edge_b, tw, th, out_dir / "turret_edge.png", samples=1, margin=8, is_gray=True)

    if gun_slots and not args.skip_ao:
        gset = set(gun_slots)
        gw, gh = _aspect_bake_size(gun_slots, max_w=2048)
        bake_emit(create_submesh("g_ao", gset), ao_b, gw, gh, out_dir / "gun_3d_ao.png", samples=args.ao_samples, margin=8, is_gray=True)
        bake_emit(create_submesh("g_ed", gset), edge_b, gw, gh, out_dir / "gun_edge.png", samples=1, margin=6, is_gray=True)

    if not is_air and ground_addon_groups and not args.skip_ao:
        for addon_k, info in ground_addon_groups.items():
            if info["faces"] < 200:
                continue
            aset = set(info["slots"])
            aw, ah = _aspect_bake_size(info["slots"], max_w=2048)
            safe_k = re.sub(r'[^a-zA-Z0-9_]+', '_', addon_k)
            bake_emit(create_submesh(f"a_ao_{safe_k}", aset), ao_b, aw, ah, out_dir / f"addon_{safe_k}_3d_ao.png", samples=args.ao_samples, margin=10, is_gray=True)
            bake_emit(create_submesh(f"a_ed_{safe_k}", aset), edge_b, aw, ah, out_dir / f"addon_{safe_k}_edge.png", samples=1, margin=6, is_gray=True)

    profile = {
        "unit_id": args.unit,
        "vehicle_type": args.vehicle_type,
        "gpu_backend": gpu_backend,
        "gltf_path": str(gltf_path),
        "base_blend": base_blend,
        "bake_dir": str(out_dir),
        "mesh_name": main_obj.name,
        "verts": len(main_obj.data.vertices),
        "polys": len(main_obj.data.polygons),
        "bbox": {
            "min": [round(mn.x, 4), round(mn.y, 4), round(mn.z, 4)],
            "max": [round(mx.x, 4), round(mx.y, 4), round(mx.z, 4)],
            "size": [round(sz.x, 4), round(sz.y, 4), round(sz.z, 4)],
            "center": [round(center.x, 4), round(center.y, 4), round(center.z, 4)],
        },
        "primary_groups": {
            "body": {"prefix": body_key, "albedo_suffix": body_suffix, "slots": body_slots},
            "turret": {"prefix": turret_key, "slots": turret_slots},
            "gun": {"prefix": gun_key, "slots": gun_slots},
        },
        "secondary_air_groups": secondary_air_groups,
        "ground_addon_groups": ground_addon_groups,
        "ground_accessory_groups": ground_accessory_groups,
        "alpha_sensitive_groups": alpha_sensitive_groups,
        "air_zone_masks": air_zone_masks,
        "template_blk_info": template_info,
        "slot_groups": slot_groups,
        "slots": slot_details,
        "uv_overlap": uv_overlap,
        "detected_wheels": wheel_info,
    }
    Path(args.profile).write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PROFILE_SAVED: {args.profile} (type={args.vehicle_type}, main={body_key}_{body_suffix}, wheels={len(wheel_info)}, gpu={gpu_backend})")


def main():
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    else:
        argv = argv[1:]

    ap = argparse.ArgumentParser(description="Unified War Thunder vehicle 3D diagnostic & pre-bake engine.")
    ap.add_argument("--blender-inner", action="store_true", help="Internal flag when running inside Blender")
    ap.add_argument("--unit", default="vehicle", help="War Thunder unit ID (e.g., it_freccia, ussr_t_80ud, f_2a)")
    ap.add_argument("--model", default=None, help="DynModel name inside .grp (defaults to --unit)")
    ap.add_argument("--vehicle-type", choices=["ground", "air"], default="ground")
    ap.add_argument("--template-dir", default=None, help="Optional UserSkins/template_<unit> dir to auto-parse official .blk")
    ap.add_argument("--template-json", default=None, help="Internal parsed template JSON path")
    ap.add_argument("--lod", type=int, default=0)
    ap.add_argument("--game-dir", default=None)
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--blender-exe", default=None)
    ap.add_argument("--wt-unpack-exe", default=None)
    ap.add_argument("--skip-unpack", action="store_true")
    ap.add_argument("--skip-ao", action="store_true")
    ap.add_argument("--ao-samples", type=int, default=24)
    ap.add_argument("--gltf", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--profile", default=None)
    args = ap.parse_args(argv)

    if args.blender_inner:
        _run_blender_inner(args)
    else:
        _run_outer(args)


if __name__ == "__main__":
    main()
