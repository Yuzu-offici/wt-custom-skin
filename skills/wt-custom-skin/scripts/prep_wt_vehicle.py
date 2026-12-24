"""
Unified War Thunder Vehicle 3D Preprocessor & Diagnostic Engine (prep_wt_vehicle.py).

Single-command pipeline for any War Thunder ground or air vehicle:
  1. Unpacks LOD 0 glTF + clean raw PNG textures via wt-unpack (outer Python mode)
  2. Imports into Blender, detects world bbox/axes, groups ALL material slots by texture prefix
  3. Renders a clean 4-view reference sheet (front-left, left-side, rear, top)
  4. Runs pixel-exact left/right UV mirror overlap diagnostics (lfull/rfull)
  5. Automatically clusters and measures wheeled/roadwheel axle centers (Xc_i, Zc) and R_tire
  6. Pre-bakes 4K/2K Cycles GPU 3D AO and edge-wear (Pointiness) maps
  7. Emits vehicle_profile.json for downstream paint/bake/render scripts

Outer usage (standard Python):
  python prep_wt_vehicle.py --unit it_freccia --model freccia --work-dir <DIR> [--vehicle-type ground|air] [--skip-ao]

Inner usage (inside Blender headless / dsh-blender):
  blender -b --python prep_wt_vehicle.py -- --blender-inner --gltf <GLTF> --out-dir <BAKE_DIR> --profile <PROFILE_JSON>
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _run_outer(args):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env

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

    gltf_path = model_dir / f"{model_name}.gltf"
    if not args.skip_unpack:
        if not wt_unpack or not os.path.isfile(wt_unpack):
            raise SystemExit("ERROR: wt-unpack binary not found. Pass --wt-unpack-exe or --skip-unpack.")
        sub_folder = "tanks" if args.vehicle_type == "ground" else "aircrafts"
        grp_candidates = glob.glob(os.path.join(game_dir, "content", "**", sub_folder, f"{unit_id}.grp"), recursive=True)
        if not grp_candidates:
            grp_candidates = glob.glob(os.path.join(game_dir, "content", "**", f"*{unit_id}*.grp"), recursive=True)
        if not grp_candidates:
            raise SystemExit(f"ERROR: No .grp archive matching '{unit_id}' found under {game_dir}\\content")
        grp_path = grp_candidates[0]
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

    # Camera & World setup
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

    # 1. Material slot grouping & per-slot bounding boxes
    slot_groups = {}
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
        prefix = texs[0].split("__")[0] if texs else "untextured"
        if prefix.endswith("_c"):
            base_key = prefix[:-2]
        else:
            base_key = prefix
        slot_groups.setdefault(base_key, []).append(mi)
        slot_details.append({
            "slot": mi,
            "material": m.name if m else None,
            "prefix": base_key,
            "faces": s[0],
            "bbox": {
                "x": [round(s[1], 3), round(s[2], 3)],
                "y": [round(s[3], 3), round(s[4], 3)],
                "z": [round(s[5], 3), round(s[6], 3)],
            },
            "textures": texs[:3],
        })

    # Identify primary body/turret/gun slot groups automatically
    def _find_group(keywords, fallback_idx=None):
        best_k, best_faces = None, -1
        for k, slots in slot_groups.items():
            kl = k.lower()
            if any(w in kl for w in keywords) and not any(ex in kl for ex in ("net_", "glass", "optic", "rifled", "mg_34", "mg_42", "browning")):
                fsum = sum(mat_stats[si][0] for si in slots if si in mat_stats)
                if fsum > best_faces:
                    best_k, best_faces = k, fsum
        if best_k:
            return best_k, slot_groups[best_k]
        if fallback_idx is not None:
            return f"slot_{fallback_idx}", [fallback_idx]
        return None, []

    body_key, body_slots = _find_group(["body", "hull", "fuselage"], fallback_idx=0)
    turret_key, turret_slots = _find_group(["turret"])
    gun_key, gun_slots = _find_group(["gun", "cannon"])

    # 2. Automatic 4-view reference render
    scene.cycles.samples = 16
    scene.cycles.use_denoising = True
    scene.render.resolution_x = 960
    scene.render.resolution_y = 540
    scene.view_settings.view_transform = 'AgX'

    dist = max(sz.x, sz.y, sz.z) * 1.15
    def aim(pos, tgt):
        cam_obj.location = Vector(pos)
        cam_obj.rotation_euler = (Vector(tgt) - Vector(pos)).to_track_quat('-Z', 'Y').to_euler()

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

    # 3. Auto-detect wheel axle centers (ground vehicles)
    wheel_info = []
    if args.vehicle_type == "ground" and body_slots:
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
            # Cluster along X by detecting density gaps > 0.22m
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

    # 4. Bake helper for UV overlap & 4K AO/Edge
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
        ao.inputs['Distance'].default_value = 0.55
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

    uv_overlap = {}
    if body_slots:
        bset = set(body_slots)
        p_l = out_dir / "body_lfull.png"
        p_r = out_dir / "body_rfull.png"
        ok_l = bake_emit(create_submesh("b_lf", bset, lambda c, n: c.y > 0.25), white_b, 2048, 2048, p_l, margin=4, is_gray=True)
        ok_r = bake_emit(create_submesh("b_rf", bset, lambda c, n: c.y < -0.25), white_b, 2048, 2048, p_r, margin=4, is_gray=True)
        if ok_l and ok_r:
            a = np.array(Image.open(p_l).convert('L')) > 127
            b = np.array(Image.open(p_r).convert('L')) > 127
            ov = int((a & b).sum())
            uv_overlap["body_full"] = {
                "left_px": int(a.sum()),
                "right_px": int(b.sum()),
                "overlap_px": ov,
                "overlap_pct": round(100.0 * ov / max(1, min(int(a.sum()), int(b.sum()))), 2),
            }

        if not args.skip_ao:
            bake_emit(create_submesh("b_ao", bset), ao_b, 4096, 4096, out_dir / "body_3d_ao.png", samples=args.ao_samples, margin=12, is_gray=True)
            bake_emit(create_submesh("b_ed", bset), edge_b, 4096, 4096, out_dir / "body_edge.png", samples=1, margin=8, is_gray=True)

    if turret_slots and not args.skip_ao:
        tset = set(turret_slots)
        bake_emit(create_submesh("t_ao", tset), ao_b, 4096, 2048, out_dir / "turret_3d_ao.png", samples=args.ao_samples, margin=12, is_gray=True)
        bake_emit(create_submesh("t_ed", tset), edge_b, 4096, 2048, out_dir / "turret_edge.png", samples=1, margin=8, is_gray=True)

    if gun_slots and not args.skip_ao:
        gset = set(gun_slots)
        bake_emit(create_submesh("g_ao", gset), ao_b, 1024, 1024, out_dir / "gun_3d_ao.png", samples=args.ao_samples, margin=8, is_gray=True)
        bake_emit(create_submesh("g_ed", gset), edge_b, 1024, 1024, out_dir / "gun_edge.png", samples=1, margin=6, is_gray=True)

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
            "body": {"prefix": body_key, "slots": body_slots},
            "turret": {"prefix": turret_key, "slots": turret_slots},
            "gun": {"prefix": gun_key, "slots": gun_slots},
        },
        "slot_groups": slot_groups,
        "slots": slot_details,
        "uv_overlap": uv_overlap,
        "detected_wheels": wheel_info,
    }
    Path(args.profile).write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PROFILE_SAVED: {args.profile} (wheels={len(wheel_info)}, gpu={gpu_backend})")


def main():
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    else:
        argv = argv[1:]

    ap = argparse.ArgumentParser(description="Unified War Thunder vehicle 3D diagnostic & pre-bake engine.")
    ap.add_argument("--blender-inner", action="store_true", help="Internal flag when running inside Blender")
    ap.add_argument("--unit", default="vehicle", help="War Thunder unit ID (e.g., it_freccia, ussr_t_80ud)")
    ap.add_argument("--model", default=None, help="DynModel name inside .grp (defaults to --unit)")
    ap.add_argument("--vehicle-type", choices=["ground", "air"], default="ground")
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
