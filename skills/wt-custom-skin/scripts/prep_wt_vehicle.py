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
import time
from pathlib import Path


def _find_grp_archive(game_dir, unit_id, vehicle_type):
    content_dir = os.path.join(game_dir, "content")
    folders = ["tanks"] if vehicle_type == "ground" else ["aircrafts", "heliaircrafts"]
    # Build progressive fallback tokens: e.g. saab_jas39c_thailand -> saab_jas39c -> saab_jas39
    # Also handle nation-prefixed archives (e.g. mirage_2000_5ei -> fr_mirage.grp)
    parts = unit_id.split("_")
    stems = [unit_id]
    for k in range(len(parts) - 1, 0, -1):
        cand = "_".join(parts[:k])
        if len(cand) >= 3 and cand not in stems:
            stems.append(cand)
    if len(parts) >= 2 and len(parts[0]) >= 4 and parts[0] not in stems:
        stems.append(parts[0])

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

    # Omnibus pack header scan (e.g. content/base/res/aircrafts/air.grp for newer jets like j_16)
    needle = unit_id.encode("ascii", errors="ignore")
    if needle:
        for folder in folders:
            for cand in sorted(glob.glob(os.path.join(content_dir, "**", folder, "*.grp"), recursive=True)):
                bn = os.path.basename(cand).lower()
                if any(ex in bn for ex in ("_logic", "_xray")):
                    continue
                try:
                    with open(cand, "rb") as fh:
                        if needle in fh.read(262144):
                            return cand
                except OSError:
                    pass
    return None


def _run_outer(args):
    t0 = time.time()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env
    from wt_skin_toolkit import parse_template_blk, run_subprocess_logged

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
            if not args.brief:
                print(f"PARSED OFFICIAL TEMPLATE BLK: {blk_cand.name} "
                      f"(prefix={template_info['airframe_from_prefix']}, suffix=_{template_info['albedo_suffix']}, stores={len(template_info['store_prefixes'])})")

    gltf_path = model_dir / f"{model_name}.gltf"
    unpack_log = bake_dir / "_logs" / "prep_unpack.log"
    if not args.skip_unpack:
        if not wt_unpack or not os.path.isfile(wt_unpack):
            raise SystemExit("ERROR: wt-unpack binary not found. Pass --wt-unpack-exe or --skip-unpack.")
        grp_path = args.grp if (args.grp and os.path.isfile(args.grp)) else _find_grp_archive(game_dir, unit_id, args.vehicle_type)
        if not grp_path:
            raise SystemExit(f"ERROR: No .grp archive matching '{unit_id}' found under {game_dir}\\content (use --grp to specify manually)")
        if not args.brief:
            print(f"UNPACKING: {grp_path} -> model='{model_name}'")
        cmd = [wt_unpack, "model", "--game", game_dir, "--lod", str(args.lod), "-o", str(model_dir), grp_path, model_name]
        res = run_subprocess_logged(cmd, log_path=str(unpack_log), brief=args.brief)
        if res.returncode != 0:
            raise SystemExit(f"ERROR: wt-unpack failed with code {res.returncode}")

        for png in model_dir.glob("*.png"):
            shutil.copy2(png, raw_dir / png.name)
        if not args.brief:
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

    prep_log = bake_dir / "_logs" / "prep_blender.log"
    if not args.brief:
        print("LAUNCHING BLENDER 3D DIAGNOSTIC & PRE-BAKE...")
    res = run_subprocess_logged(b_cmd, log_path=str(prep_log), brief=args.brief)
    if res.returncode != 0:
        raise SystemExit(f"ERROR: Blender inner stage exited with code {res.returncode}")
    elapsed = round(time.time() - t0, 2)
    lookup_info = None
    if getattr(args, "build_lookup_cache", False):
        import wt_uv_lookup
        lk_dir = str(model_dir / "lookup_cache")
        lookup_info = wt_uv_lookup.build_lookup_cache(
            str(gltf_path), lk_dir, blender_exe=env["blender_exe"],
        )

    if args.brief:
        prof = json.loads(profile_json.read_text(encoding="utf-8-sig"))
        sz_summary = {
            zn: {"target": zi["target"], "area_m2": zi["valid_area_m2"], "r_max": zi["safe_circle"]["max_radius"]}
            for zn, zi in (prof.get("safe_zones") or {}).items()
        }
        out_obj = {
            "ok": True, "step": "prep", "unit_id": unit_id, "vehicle_type": args.vehicle_type,
            "elapsed_s": elapsed, "gpu": prof.get("gpu_backend"),
            "wheels": len(prof.get("detected_wheels") or []),
            "safe_zones": sz_summary,
            "profile": str(profile_json),
            "log": str(prep_log),
        }
        if lookup_info:
            out_obj["lookup_cache"] = lookup_info["out_dir"]
        print(json.dumps(out_obj, ensure_ascii=False))
    else:
        print(f"PREP_COMPLETE ({elapsed}s) :: profile={profile_json}")
        if lookup_info:
            print(f"LOOKUP_CACHE :: {lookup_info['out_dir']} ({lookup_info['elapsed_sec']}s)")


def _run_blender_inner(args):
    import bpy
    import bmesh
    import numpy as np
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree
    from PIL import Image, ImageDraw, ImageFilter
    try:
        import cv2
    except ImportError:
        cv2 = None

    def _bin_erode(arr_u8, k=3):
        if cv2 is not None:
            return cv2.erode(arr_u8, np.ones((k, k), np.uint8))
        im = Image.fromarray((arr_u8 > 0).astype(np.uint8) * 255, 'L').filter(ImageFilter.MinFilter(k))
        return (np.array(im) > 127).astype(np.uint8)

    def _bin_dilate(arr_u8, k=5):
        if cv2 is not None:
            return cv2.dilate(arr_u8, np.ones((k, k), np.uint8))
        im = Image.fromarray((arr_u8 > 0).astype(np.uint8) * 255, 'L').filter(ImageFilter.MaxFilter(k))
        return (np.array(im) > 127).astype(np.uint8)

    def _bin_dist_transform(arr_u8):
        if cv2 is not None:
            return cv2.distanceTransform(arr_u8, cv2.DIST_L2, 5)
        h, w = arr_u8.shape
        padded = np.pad(arr_u8 > 0, 1, mode='constant', constant_values=False)
        # Boundary zero pixels adjacent to interior
        ys_in, xs_in = np.where(arr_u8 > 0)
        if len(ys_in) == 0:
            return np.zeros((h, w), dtype=np.float32)
        nbr_in = (
            padded[1:-1, :-2] | padded[1:-1, 2:] |
            padded[:-2, 1:-1] | padded[2:, 1:-1]
        )
        zero_border = (~(arr_u8 > 0)) & nbr_in
        ys_b, xs_b = np.where(zero_border)
        # Include outer frame border
        b_pts = list(zip(ys_b.tolist(), xs_b.tolist()))
        for r in range(h):
            if arr_u8[r, 0]: b_pts.append((r, -1))
            if arr_u8[r, w - 1]: b_pts.append((r, w))
        for c in range(w):
            if arr_u8[0, c]: b_pts.append((-1, c))
            if arr_u8[h - 1, c]: b_pts.append((h, c))
        if not b_pts:
            return np.ones((h, w), dtype=np.float32)
        bp = np.array(b_pts, dtype=np.float32)
        ip = np.stack([ys_in, xs_in], axis=1).astype(np.float32)
        dt = np.zeros((h, w), dtype=np.float32)
        chunk = 1024
        for s in range(0, len(ip), chunk):
            diff = ip[s:s + chunk, None, :] - bp[None, :, :]
            d2 = (diff * diff).sum(axis=2).min(axis=1)
            dt[ys_in[s:s + chunk], xs_in[s:s + chunk]] = np.sqrt(d2)
        return dt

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
        acc_kw = ("bag_", "bag_roll", "water_barrel", "gas_jerrycan", "ammo_box", "mg_",
                  "phys_track", "_track", "attch_", "smooth_barrel")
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
        uv_lay2 = bm2.loops.layers.uv.active
        to_del = []
        for f in bm2.faces:
            if f.material_index not in mat_set:
                to_del.append(f)
                continue
            # Filter degenerate full-UV dummy/sensor quads (e.g. 0.0001m^2 pitot/light cards with UV [0..1]x[0..1]
            # that otherwise splash across 100% of the 4K canvas during Cycles baking!)
            if uv_lay2 is not None and len(f.loops) >= 3:
                us = [l[uv_lay2].uv.x for l in f.loops]
                vs = [l[uv_lay2].uv.y for l in f.loops]
                du_uv = max(us) - min(us)
                dv_uv = max(vs) - min(vs)
                if (du_uv > 0.45 and dv_uv > 0.45) or (du_uv * dv_uv > 0.16 and f.calc_area() < 0.25):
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

    def _compute_uv_conflict_mask(slot_set, out_png, grid_size=1024, xz_thresh=0.32, min_tri_area=0.0005):
        """
        Exact UV-space multi-part reuse / conflict detector.
        Flags UV islands reused by spatially separated parts along X/Z (roadwheels, repeated ERA bricks,
        radiator louvers, mudguards, multi-copy fittings) while intentionally ignoring:
          - thin armor plate backfaces (same X/Z, opposite normal, ~1cm apart)
          - left/right mirror pairs (handled selectively by body_lfull/body_rfull)
          - tiny <2cm bolts/screws (tri.area < min_tri_area) that borrow main hull UV color
        """
        mesh = main_obj.data
        mesh.calc_loop_triangles()
        uv_layer = mesh.uv_layers.active
        if not uv_layer or not slot_set:
            return None, None

        uv_data = uv_layer.data
        G = grid_size

        inf = 1e9
        min_xz = np.full((G, G, 2), inf, dtype=np.float32)
        max_xz = np.full((G, G, 2), -inf, dtype=np.float32)
        covered = np.zeros((G, G), dtype=np.bool_)

        small_px, small_py = [], []
        small_xz = []
        large_tris = []

        for tri in mesh.loop_triangles:
            if tri.material_index not in slot_set:
                continue
            if tri.area < min_tri_area:
                continue
            li0, li1, li2 = tri.loops
            uv0 = uv_data[li0].uv
            uv1 = uv_data[li1].uv
            uv2 = uv_data[li2].uv
            u0, v0 = uv0.x % 1.0, uv0.y % 1.0
            u1, v1 = uv1.x % 1.0, uv1.y % 1.0
            u2, v2 = uv2.x % 1.0, uv2.y % 1.0

            x0, y0 = u0 * (G - 1), (1.0 - v0) * (G - 1)
            x1, y1 = u1 * (G - 1), (1.0 - v1) * (G - 1)
            x2, y2 = u2 * (G - 1), (1.0 - v2) * (G - 1)

            c_w = mw @ tri.center
            cxz = (c_w.x, c_w.z)

            du = max(x0, x1, x2) - min(x0, x1, x2)
            dv = max(y0, y1, y2) - min(y0, y1, y2)
            if du <= 2.5 and dv <= 2.5:
                cx_px = int(round((x0 + x1 + x2) / 3.0))
                cy_px = int(round((y0 + y1 + y2) / 3.0))
                if 0 <= cx_px < G and 0 <= cy_px < G:
                    small_px.append(cx_px)
                    small_py.append(cy_px)
                    small_xz.append(cxz)
            else:
                large_tris.append((x0, y0, x1, y1, x2, y2, cxz))

        if small_px:
            spx = np.array(small_px, dtype=np.int32)
            spy = np.array(small_py, dtype=np.int32)
            sxz = np.array(small_xz, dtype=np.float32)
            covered[spy, spx] = True
            for ch in range(2):
                np.minimum.at(min_xz[:, :, ch], (spy, spx), sxz[:, ch])
                np.maximum.at(max_xz[:, :, ch], (spy, spx), sxz[:, ch])

        for x0, y0, x1, y1, x2, y2, cxz in large_tris:
            mx_u = (x0 + x1 + x2) / 3.0
            my_v = (y0 + y1 + y2) / 3.0
            pts = np.array([
                [int(round(mx_u + (x0 - mx_u) * 0.90)), int(round(my_v + (y0 - my_v) * 0.90))],
                [int(round(mx_u + (x1 - mx_u) * 0.90)), int(round(my_v + (y1 - my_v) * 0.90))],
                [int(round(mx_u + (x2 - mx_u) * 0.90)), int(round(my_v + (y2 - my_v) * 0.90))],
            ], dtype=np.int32)
            bx0 = max(0, int(pts[:, 0].min()))
            bx1 = min(G - 1, int(pts[:, 0].max()))
            by0 = max(0, int(pts[:, 1].min()))
            by1 = min(G - 1, int(pts[:, 1].max()))
            if bx1 < bx0 or by1 < by0:
                continue
            if (bx1 - bx0) > G * 0.75 or (by1 - by0) > G * 0.75:
                continue
            roi_h, roi_w = by1 - by0 + 1, bx1 - bx0 + 1
            loc_pts = pts - np.array([[bx0, by0]], dtype=np.int32)
            if cv2 is not None:
                roi_mask = np.zeros((roi_h, roi_w), dtype=np.uint8)
                cv2.fillConvexPoly(roi_mask, loc_pts, 1)
            else:
                rim = Image.new('L', (roi_w, roi_h), 0)
                ImageDraw.Draw(rim).polygon([(int(p[0]), int(p[1])) for p in loc_pts], fill=1)
                roi_mask = np.array(rim, dtype=np.uint8)
            ys_l, xs_l = np.where(roi_mask > 0)
            if len(ys_l) == 0:
                continue
            ys_g = ys_l + by0
            xs_g = xs_l + bx0
            covered[ys_g, xs_g] = True
            for ch in range(2):
                min_xz[ys_g, xs_g, ch] = np.minimum(min_xz[ys_g, xs_g, ch], cxz[ch])
                max_xz[ys_g, xs_g, ch] = np.maximum(max_xz[ys_g, xs_g, ch], cxz[ch])

        xz_span = np.zeros((G, G), dtype=np.float32)
        dxz = max_xz[covered] - min_xz[covered]
        xz_span[covered] = np.sqrt((dxz * dxz).sum(axis=1))

        conflict = (covered & (xz_span > xz_thresh)).astype(np.uint8)
        conflict = _bin_dilate(_bin_erode(conflict, 3), 3)
        conflict_dil = _bin_dilate(conflict, 5)

        Image.fromarray((conflict_dil * 255).astype(np.uint8), 'L').save(str(out_png))
        cov_px = int(covered.sum())
        conf_px = int(conflict.sum())
        stats = {
            "mask_path": str(out_png),
            "grid_size": G,
            "covered_px": cov_px,
            "conflict_px": conf_px,
            "conflict_pct": round(100.0 * conf_px / max(1, cov_px), 2),
        }
        return conflict_dil > 0, stats

    def _largest_interior_rect(bin_u8, max_aspect=5.5):
        """Exact O(H*W) largest usable axis-aligned rectangle inside a binary mask (avoids ultra-thin ribbons)."""
        h, w = bin_u8.shape
        heights = np.zeros(w, dtype=np.int32)
        best_usable = (0, 0, 0, 0, 0)
        best_any = (0, 0, 0, 0, 0)
        for r in range(h):
            row = bin_u8[r]
            heights = np.where(row > 0, heights + 1, 0)
            stack = []
            for c in range(w + 1):
                cur_h = int(heights[c]) if c < w else 0
                start_c = c
                while stack and stack[-1][1] > cur_h:
                    sc, sh = stack.pop()
                    sw = c - sc
                    area = sh * sw
                    if area > best_any[4]:
                        best_any = (r - sh + 1, sc, r + 1, c, area)
                    if sh >= 3 and sw >= 3 and max(sw / sh, sh / sw) <= max_aspect and area > best_usable[4]:
                        best_usable = (r - sh + 1, sc, r + 1, c, area)
                    start_c = sc
                if cur_h > 0:
                    stack.append((start_c, cur_h))
        return best_usable if best_usable[4] > 0 else best_any

    mesh_health = {}

    def _audit_and_sanitize_bmesh(bm_w):
        """
        OrthoTex exp04 / 5.2.5 inspired geometry guard:
        1. Count coincident vertices (0.5 mm quantized) for overlapping-mesh diagnostics.
        2. Strip non-paintable FX / cutout / glass slots (weapon_fire, jet_flame, optic_glass, net_*)
           from the temporary raycast bmesh so invisible cards never block BVH occlusion rays.
        3. Classify connected face components into closed manifolds vs open shells (canopy/flaps);
           flip inward-facing closed manifolds via signed volume ONLY on this temporary bmesh
           (never alters exported glTF geometry or native UV).
        """
        nonlocal mesh_health
        fx_re = re.compile(r"(weapon_fire|jet_flame|flame_diamond|optic_glass|canopy_glass|_glass\b|^glass\b|\bnet_|camo_net)", re.I)
        fx_slots = set()
        for sd in slot_details:
            nm = f"{sd.get('prefix', '')} {sd.get('mat_name', '')} {sd.get('tex', '')}"
            if fx_re.search(nm):
                fx_slots.add(int(sd["slot"]))

        # 1. Coincident vertex check (before stripping)
        q_counts = {}
        for v in bm_w.verts:
            k = (int(round(v.co.x * 2000)), int(round(v.co.y * 2000)), int(round(v.co.z * 2000)))
            q_counts[k] = q_counts.get(k, 0) + 1
        coincident_groups = sum(1 for c in q_counts.values() if c > 1)
        coincident_verts = sum(c - 1 for c in q_counts.values() if c > 1)
        total_verts = max(1, len(bm_w.verts))

        # 2. Strip FX / transparent slots from raycast bmesh
        stripped_fx_faces = 0
        if fx_slots:
            to_del = [f for f in bm_w.faces if f.material_index in fx_slots]
            stripped_fx_faces = len(to_del)
            if to_del:
                bmesh.ops.delete(bm_w, geom=to_del, context='FACES')
        bm_w.faces.ensure_lookup_table()

        # 3. Welded topology audit on a disposable copy (glTF splits vertices along UV/hard seams!)
        # Tag each original face index so inverted closed shells map cleanly back without touching UVs.
        orig_lay = bm_w.faces.layers.int.new("_orig_fi")
        for idx_f, f in enumerate(bm_w.faces):
            f[orig_lay] = idx_f
        bm_topo = bm_w.copy()
        bmesh.ops.remove_doubles(bm_topo, verts=bm_topo.verts[:], dist=0.0005)
        bm_topo.faces.ensure_lookup_table()
        topo_orig_lay = bm_topo.faces.layers.int.get("_orig_fi")

        visited = set()
        closed_shells = 0
        inverted_closed = 0
        inverted_faces_fixed = 0
        open_shells = 0
        open_shell_faces = 0
        flip_orig_indices = []

        for f in bm_topo.faces:
            fi = f.index
            if fi in visited:
                continue
            comp = []
            stack = [f]
            visited.add(fi)
            is_closed = True
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for e in cur.edges:
                    if len(e.link_faces) != 2:
                        is_closed = False
                    for nf in e.link_faces:
                        nfi = nf.index
                        if nfi not in visited:
                            visited.add(nfi)
                            stack.append(nf)
            if is_closed and len(comp) >= 4:
                closed_shells += 1
                vol6 = 0.0
                for cf in comp:
                    vs = cf.verts
                    if len(vs) >= 3:
                        v0, v1, v2 = vs[0].co, vs[1].co, vs[2].co
                        vol6 += v0.dot(v1.cross(v2))
                if (vol6 / 6.0) < -1e-7:
                    inverted_closed += 1
                    inverted_faces_fixed += len(comp)
                    if topo_orig_lay is not None:
                        for cf in comp:
                            flip_orig_indices.append(int(cf[topo_orig_lay]))
            else:
                open_shells += 1
                open_shell_faces += len(comp)

        bm_topo.free()
        for oidx in flip_orig_indices:
            if 0 <= oidx < len(bm_w.faces):
                bm_w.faces[oidx].normal_flip()
        bm_w.faces.layers.int.remove(orig_lay)
        bm_w.normal_update()
        mesh_health = {
            "total_verts": total_verts,
            "coincident_verts": int(coincident_verts),
            "coincident_vert_pct": round(coincident_verts * 100.0 / total_verts, 3),
            "coincident_groups": int(coincident_groups),
            "stripped_fx_slots": sorted(fx_slots),
            "stripped_fx_faces": int(stripped_fx_faces),
            "closed_shells": int(closed_shells),
            "inverted_closed_shells_fixed": int(inverted_closed),
            "inverted_faces_fixed": int(inverted_faces_fixed),
            "open_shells": int(open_shells),
            "open_shell_faces": int(open_shell_faces),
        }
        return mesh_health

    def _compute_safe_zones(uv_conflict_lookup):
        """
        BVHTree world-space raycast geometric solver.
        Computes exact unoccluded flat safe_rect & max-inscribed safe_circle in right-handed
        tangent coordinates (T_u x T_v = N_proj) for every standard ground or air zone.
        Eliminates blind coordinate guessing and prevents hatched/occluded decal notches.
        """
        bm_w = bmesh.new()
        bm_w.from_mesh(main_obj.data)
        bm_w.transform(mw)
        bmesh.ops.triangulate(bm_w, faces=bm_w.faces[:])
        bm_w.faces.ensure_lookup_table()
        _audit_and_sanitize_bmesh(bm_w)
        uv_lay = bm_w.loops.layers.uv.active
        bvh = BVHTree.FromBMesh(bm_w)

        def _face_is_conflict(face, slot_key):
            cmap = uv_conflict_lookup.get(slot_key)
            if cmap is None or uv_lay is None:
                return False
            G = cmap.shape[0]
            us = [l[uv_lay].uv.x % 1.0 for l in face.loops]
            vs = [l[uv_lay].uv.y % 1.0 for l in face.loops]
            px = min(G - 1, max(0, int(round((sum(us) / len(us)) * (G - 1)))))
            py = min(G - 1, max(0, int(round((1.0 - sum(vs) / len(vs)) * (G - 1)))))
            return bool(cmap[py, px])

        def _is_on_wheel(pt):
            for w in wheel_info:
                dx = pt.x - w["xc"]
                dz = pt.z - w["zc"]
                if (dx * dx + dz * dz) <= (w["r_tire"] + 0.04) ** 2:
                    return True
            return False

        # Estimate turret X/Z bounds for clean engine_deck separation on ground vehicles
        turret_x_min, turret_x_max, turret_z_min = None, None, None
        if turret_slots:
            ts_set = set(turret_slots)
            t_xs = [s["bbox"]["x"] for s in slot_details if s["slot"] in ts_set]
            t_zs = [s["bbox"]["z"] for s in slot_details if s["slot"] in ts_set]
            if t_xs:
                turret_x_min = min(b[0] for b in t_xs)
                turret_x_max = max(b[1] for b in t_xs)
                turret_z_min = min(b[0] for b in t_zs)

        # Measure real average UFP glacis normal on ground vehicles (prevents slope stretching)
        ufp_n_proj = Vector((0.45, 0.0, 0.893)).normalized()
        if not is_air and body_slots:
            bset = set(body_slots)
            front_x_cut = mn.x + sz.x * 0.62
            acc_n = Vector((0.0, 0.0, 0.0))
            for f in bm_w.faces:
                if f.material_index not in bset:
                    continue
                fc = f.calc_center_median()
                if fc.x > front_x_cut and f.normal.x > 0.25 and f.normal.z > 0.12 and abs(f.normal.y) < 0.35:
                    acc_n += f.normal * f.calc_area()
            if acc_n.length > 1e-4:
                ufp_n_proj = Vector((max(0.20, acc_n.x), 0.0, max(0.05, acc_n.z))).normalized()

        # Project all 8 bbox corners into any (T_u, T_v, N_proj) frame
        corners = [
            Vector((x, y, z))
            for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)
        ]

        def _scan_zone(zone_name, target_key, target_slots, t_u, t_v, n_proj,
                       n_dot_min=0.68, extra_pred=None, flat_depth_tol=None, exclude_wheels=False):
            if not target_slots:
                return None
            tset = set(target_slots)
            tu = Vector(t_u).normalized()
            tv = Vector(t_v).normalized()
            np_v = Vector(n_proj).normalized()

            # Use target slots' own bbox (not gun barrel's 9m bbox) for crisp 2-3cm grid resolution
            t_bxs = [s["bbox"]["x"] for s in slot_details if s["slot"] in tset]
            t_bys = [s["bbox"]["y"] for s in slot_details if s["slot"] in tset]
            t_bzs = [s["bbox"]["z"] for s in slot_details if s["slot"] in tset]
            if t_bxs:
                z_corners = [
                    Vector((x, y, z))
                    for x in (min(b[0] for b in t_bxs), max(b[1] for b in t_bxs))
                    for y in (min(b[0] for b in t_bys), max(b[1] for b in t_bys))
                    for z in (min(b[0] for b in t_bzs), max(b[1] for b in t_bzs))
                ]
            else:
                z_corners = corners

            us = [c.dot(tu) for c in z_corners]
            vs = [c.dot(tv) for c in z_corners]
            ns = [c.dot(np_v) for c in corners]
            u0, u1 = min(us), max(us)
            v0, v1 = min(vs), max(vs)
            n_max = max(ns) + 2.0
            max_dist = (max(ns) - min(ns)) + 4.0

            span_uv = max(u1 - u0, v1 - v0)
            step = max(span_uv / 180.0, 0.018)
            nu = max(16, int(round((u1 - u0) / step)))
            nv = max(16, int(round((v1 - v0) / step)))
            du = (u1 - u0) / nu
            dv = (v1 - v0) / nv

            valid = np.zeros((nv, nu), dtype=np.uint8)
            depth_grid = np.full((nv, nu), np.nan, dtype=np.float32)
            ray_dir = -np_v

            for iv in range(nv):
                vc = v0 + (iv + 0.5) * dv
                base_v = tv * vc + np_v * n_max
                for iu in range(nu):
                    uc = u0 + (iu + 0.5) * du
                    origin = base_v + tu * uc
                    loc, nrm, fidx, dist = bvh.ray_cast(origin, ray_dir, max_dist)
                    if loc is None or fidx is None:
                        continue
                    face = bm_w.faces[fidx]
                    if face.material_index not in tset:
                        continue
                    if nrm.dot(np_v) < n_dot_min:
                        continue
                    if exclude_wheels and _is_on_wheel(loc):
                        continue
                    if extra_pred is not None and not extra_pred(loc, nrm):
                        continue
                    if _face_is_conflict(face, target_key):
                        continue
                    valid[iv, iu] = 1
                    depth_grid[iv, iu] = loc.dot(np_v)

            if flat_depth_tol is not None and valid.sum() > 20:
                vals = depth_grid[valid > 0]
                # Use 60th percentile depth (favors raised main armor roof/deck over deep crevices)
                ref_d = float(np.percentile(vals, 60))
                valid = np.where((valid > 0) & (np.abs(depth_grid - ref_d) <= flat_depth_tol), 1, 0).astype(np.uint8)

            valid_px = int(valid.sum())
            if valid_px < 12:
                return None

            # Bridge only isolated 1-cell (~3cm) rivet/bolt speckles (surrounded by >=68% solid armor),
            # while NEVER bridging parallel slatted radiator louver gaps (<60% local density)
            k5 = np.ones((5, 5), dtype=np.float32) / 25.0
            if cv2 is not None:
                local_dens = cv2.filter2D(valid.astype(np.float32), -1, k5, borderType=cv2.BORDER_CONSTANT)
            else:
                pad2 = np.pad(valid.astype(np.float32), 2, mode='constant')
                local_dens = sum(
                    pad2[dr:dr + valid.shape[0], dc:dc + valid.shape[1]]
                    for dr in range(5) for dc in range(5)
                ) / 25.0
            valid_closed = _bin_erode(_bin_dilate(valid, 3), 3)
            valid_solid = ((valid_closed > 0) & ((valid > 0) | (local_dens >= 0.68))).astype(np.uint8)
            valid_safe = _bin_erode(valid_solid, 3)
            if valid_safe.sum() < 9:
                valid_safe = valid_solid if valid_solid.sum() >= 9 else valid
            valid_safe = valid_safe.copy()
            valid_safe[0, :] = 0
            valid_safe[-1, :] = 0
            valid_safe[:, 0] = 0
            valid_safe[:, -1] = 0
            if valid_safe.sum() < 4:
                return None

            # 1. Exact maximum inscribed circle via Euclidean distance transform
            dt = _bin_dist_transform(valid_safe)
            max_idx = np.unravel_index(int(np.argmax(dt)), dt.shape)
            max_r_px = float(dt[max_idx])
            cell_m = 0.5 * (du + dv)
            c_u = u0 + (max_idx[1] + 0.5) * du
            c_v = v0 + (max_idx[0] + 0.5) * dv
            max_r_m = max(0.02, max_r_px * cell_m)
            c_depth = float(depth_grid[max_idx]) if not np.isnan(depth_grid[max_idx]) else float(np.nanmedian(depth_grid[valid > 0]))
            c_xyz = tu * c_u + tv * c_v + np_v * c_depth

            # 2. Exact largest interior axis-aligned rectangle
            r0, c0, r1, c1, rect_area = _largest_interior_rect(valid_safe)
            ru0 = u0 + c0 * du
            ru1 = u0 + c1 * du
            rv0 = v0 + r0 * dv
            rv1 = v0 + r1 * dv
            rw = max(0.02, ru1 - ru0)
            rh = max(0.02, rv1 - rv0)

            # 3. Full valid bounding box & depth slab range (prevents opposite-wall / interior-floor projection bleed)
            vy, vx = np.where(valid > 0)
            bu0, bu1 = u0 + int(vx.min()) * du, u0 + (int(vx.max()) + 1) * du
            bv0, bv1 = v0 + int(vy.min()) * dv, v0 + (int(vy.max()) + 1) * dv
            v_depths = depth_grid[valid > 0]
            d_min = float(np.percentile(v_depths, 2)) - 0.12
            d_max = float(np.percentile(v_depths, 98)) + 0.14

            return {
                "zone": zone_name,
                "target": target_key,
                "frame": {
                    "t_u": [round(tu.x, 5), round(tu.y, 5), round(tu.z, 5)],
                    "t_v": [round(tv.x, 5), round(tv.y, 5), round(tv.z, 5)],
                    "n_proj": [round(np_v.x, 5), round(np_v.y, 5), round(np_v.z, 5)],
                    "n_dot_min": round(float(n_dot_min), 3),
                    "depth_range": [round(d_min, 4), round(d_max, 4)],
                },
                "valid_area_m2": round(float(valid_px * du * dv), 3),
                "safe_circle": {
                    "center_u": round(float(c_u), 4),
                    "center_v": round(float(c_v), 4),
                    "max_radius": round(float(max_r_m), 4),
                    "center_xyz": [round(float(c_xyz.x), 3), round(float(c_xyz.y), 3), round(float(c_xyz.z), 3)],
                },
                "safe_rect": {
                    "u_min": round(float(ru0), 4),
                    "u_max": round(float(ru1), 4),
                    "v_min": round(float(rv0), 4),
                    "v_max": round(float(rv1), 4),
                    "width": round(float(rw), 4),
                    "height": round(float(rh), 4),
                    "aspect": round(float(rw / max(rh, 1e-4)), 3),
                },
                "valid_bbox": {
                    "u_min": round(float(bu0), 4),
                    "u_max": round(float(bu1), 4),
                    "v_min": round(float(bv0), 4),
                    "v_max": round(float(bv1), 4),
                    "width": round(float(bu1 - bu0), 4),
                    "height": round(float(bv1 - bv0), 4),
                },
            }

        zones = {}
        if is_air:
            tail_x_cut = mn.x + sz.x * 0.34
            tail_z_cut = center.z + sz.z * 0.08
            specs = [
                ("top_planform",   "body", body_slots, (0, -1, 0), (1, 0, 0), (0, 0, 1),  0.45, None, None, False),
                ("top_wing_left",  "body", body_slots, (0, -1, 0), (1, 0, 0), (0, 0, 1),  0.45, lambda p, n: p.y > sz.y * 0.06, None, False),
                ("top_wing_right", "body", body_slots, (0, -1, 0), (1, 0, 0), (0, 0, 1),  0.45, lambda p, n: p.y < -sz.y * 0.06, None, False),
                ("top_spine",      "body", body_slots, (0, -1, 0), (1, 0, 0), (0, 0, 1),  0.50, lambda p, n: abs(p.y) <= sz.y * 0.16, None, False),
                ("bottom_belly",   "body", body_slots, (0, 1, 0),  (1, 0, 0), (0, 0, -1), 0.45, None, None, False),
                ("tail_left",      "body", body_slots, (-1, 0, 0), (0, 0, 1), (0, 1, 0),  0.50, lambda p, n: p.x < tail_x_cut and p.z > tail_z_cut, None, False),
                ("tail_right",     "body", body_slots, (1, 0, 0),  (0, 0, 1), (0, -1, 0), 0.50, lambda p, n: p.x < tail_x_cut and p.z > tail_z_cut, None, False),
                ("fuselage_left",  "body", body_slots, (-1, 0, 0), (0, 0, 1), (0, 1, 0),  0.50, lambda p, n: p.x >= tail_x_cut, None, False),
                ("fuselage_right", "body", body_slots, (1, 0, 0),  (0, 0, 1), (0, -1, 0), 0.50, lambda p, n: p.x >= tail_x_cut, None, False),
            ]
        else:
            rear_deck_x_max = (turret_x_min + 0.35) if turret_x_min is not None else (center.x + sz.x * 0.05)
            ufp_x_min = mn.x + sz.x * 0.55
            ufp_t_v = (-ufp_n_proj.z, 0.0, ufp_n_proj.x)
            specs = [
                ("engine_deck",  "body",   body_slots,   (0, -1, 0), (1, 0, 0), (0, 0, 1),  0.72, lambda p, n: p.x <= rear_deck_x_max, 0.28, False),
                ("hull_top",     "body",   body_slots,   (0, -1, 0), (1, 0, 0), (0, 0, 1),  0.70, None, 0.35, False),
                ("ufp",          "body",   body_slots,   (0, 1, 0),  ufp_t_v,   tuple(ufp_n_proj), 0.68, lambda p, n: p.x >= ufp_x_min, 0.32, False),
                ("left_side",    "body",   body_slots,   (-1, 0, 0), (0, 0, 1), (0, 1, 0),  0.68, None, 0.32, True),
                ("right_side",   "body",   body_slots,   (1, 0, 0),  (0, 0, 1), (0, -1, 0), 0.68, None, 0.32, True),
                ("rear_hull",    "body",   body_slots,   (0, -1, 0), (0, 0, 1), (-1, 0, 0), 0.58, None, 0.38, False),
                ("turret_top",   "turret", turret_slots, (0, -1, 0), (1, 0, 0), (0, 0, 1),  0.68, None, 0.22, False),
                ("turret_left",  "turret", turret_slots, (-1, 0, 0), (0, 0, 1), (0, 1, 0),  0.55, None, 0.35, False),
                ("turret_right", "turret", turret_slots, (1, 0, 0),  (0, 0, 1), (0, -1, 0), 0.55, None, 0.35, False),
                ("turret_rear",  "turret", turret_slots, (0, -1, 0), (0, 0, 1), (-1, 0, 0), 0.55, None, 0.35, False),
            ]

        for zname, tkey, tslots, tu, tv, np_v, ndm, pred, dtol, ex_w in specs:
            info = _scan_zone(zname, tkey, tslots, tu, tv, np_v, ndm, pred, dtol, ex_w)
            if info is not None:
                zones[zname] = info

        bm_w.free()
        return zones

    uv_overlap = {}
    uv_conflicts = {}
    uv_conflict_lookup = {}
    air_zone_masks = {}
    ground_zone_masks = {}

    if body_slots:
        bset = set(body_slots)
        p_l = out_dir / "body_lfull.png"
        p_r = out_dir / "body_rfull.png"
        ok_l = bake_emit(create_submesh("b_lf", bset, lambda c, n: c.y > 0.25), white_b, 2048, 2048, p_l, margin=4, is_gray=True)
        ok_r = bake_emit(create_submesh("b_rf", bset, lambda c, n: c.y < -0.25), white_b, 2048, 2048, p_r, margin=4, is_gray=True)
        if ok_l and ok_r:
            uv_overlap["left_vs_right"] = _measure_overlap(p_l, p_r)

        # Compute exact multi-part UV conflict mask for body
        b_conf_map, b_conf_stats = _compute_uv_conflict_mask(bset, out_dir / "body_uv_conflict.png", grid_size=1024)
        if b_conf_stats is not None:
            uv_conflicts["body"] = b_conf_stats
            uv_conflict_lookup["body"] = b_conf_map

        if turret_slots:
            t_conf_map, t_conf_stats = _compute_uv_conflict_mask(set(turret_slots), out_dir / "turret_uv_conflict.png", grid_size=1024)
            if t_conf_stats is not None:
                uv_conflicts["turret"] = t_conf_stats
                uv_conflict_lookup["turret"] = t_conf_map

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
        else:
            # Ground zone geometric masks (top deck, front glacis, rear hull, left/right sides)
            ground_preds = {
                "body_top":   lambda c, n: n.z > 0.68,
                "body_front": lambda c, n: (c.x > mn.x + sz.x * 0.52) and (n.x > 0.28),
                "body_rear":  lambda c, n: n.x < -0.55,
                "body_left":  lambda c, n: n.y > 0.65,
                "body_right": lambda c, n: n.y < -0.65,
            }
            for zname, pred in ground_preds.items():
                zp = out_dir / f"{zname}_msk.png"
                if bake_emit(create_submesh(f"m_{zname}", bset, pred), white_b, 2048, 2048, zp, margin=4, is_gray=True):
                    ground_zone_masks[zname] = str(zp)
            if turret_slots:
                tset_m = set(turret_slots)
                for zname, pred in (
                    ("turret_lfull", lambda c, n: c.y > 0.20),
                    ("turret_rfull", lambda c, n: c.y < -0.20),
                    ("turret_top",   lambda c, n: n.z > 0.65),
                ):
                    zp = out_dir / f"{zname}_msk.png"
                    if bake_emit(create_submesh(f"m_{zname}", tset_m, pred), white_b, 2048, 2048, zp, margin=4, is_gray=True):
                        ground_zone_masks[zname] = str(zp)

        safe_zones = _compute_safe_zones(uv_conflict_lookup)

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
    else:
        safe_zones = {}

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
        "ground_zone_masks": ground_zone_masks,
        "safe_zones": safe_zones,
        "mesh_health": mesh_health,
        "uv_conflicts": uv_conflicts,
        "template_blk_info": template_info,
        "slot_groups": slot_groups,
        "slots": slot_details,
        "uv_overlap": uv_overlap,
        "detected_wheels": wheel_info,
    }
    Path(args.profile).write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PROFILE_SAVED: {args.profile} (type={args.vehicle_type}, main={body_key}_{body_suffix}, wheels={len(wheel_info)}, safe_zones={len(safe_zones)}, gpu={gpu_backend})")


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
    ap.add_argument("--grp", default=None, help="Optional explicit .grp archive path override")
    ap.add_argument("--game-dir", default=None)
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--blender-exe", default=None)
    ap.add_argument("--wt-unpack-exe", default=None)
    ap.add_argument("--skip-unpack", action="store_true")
    ap.add_argument("--skip-ao", action="store_true")
    ap.add_argument("--ao-samples", type=int, default=24)
    ap.add_argument("--build-lookup-cache", action="store_true", help="Also bake 4-view pixel<->UV/3D lookup cache for sub-second pick/proof")
    ap.add_argument("--brief", action="store_true", help="Compact JSON receipt mode (redirects verbose Blender/wt-unpack logs to _logs/)")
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
