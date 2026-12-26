"""
BBox-Adaptive 6-View Cycles GPU Verification Renderer (render_wt_6view.py).
Reads vehicle_profile.json produced by prep_wt_vehicle.py, swaps in final _c.png/_a.png
textures, binds physical clearcoat vs matte-rubber (ground) or airframe silk vs bare-metal
nozzle (air) masks, auto-computes 6 optimal camera angles + studio lighting (including
BellyStudioLight + Bottom Belly & Top Planform views for aircraft), renders 1280x720
images + 3x2 contact sheet, and saves an inspectable .blend.

Usage (inside Blender or via dsh-blender blender_run):
  blender -b --python render_wt_6view.py -- \
    --profile <vehicle_profile.json> \
    --final-dir <final_png_dir> \
    --out-dir <render_out_dir> \
    --out-blend <inspectable.blend> \
    [--label-prefix "v1"] [--gloss] [--samples 48]
"""

import argparse
import json
import os
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector
from PIL import Image, ImageDraw


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else argv[1:]

    ap = argparse.ArgumentParser(description="BBox-adaptive 6-view GPU verification renderer (ground & air).")
    ap.add_argument("--profile", required=True, help="Path to vehicle_profile.json")
    ap.add_argument("--final-dir", required=True, help="Folder containing final *_c.png / *_a.png textures")
    ap.add_argument("--out-dir", required=True, help="Output directory for 6-view PNGs")
    ap.add_argument("--out-blend", default=None, help="Optional inspectable .blend output path")
    ap.add_argument("--phys-mask", default=None, help="Optional body_phys_msk.png (ground) or air_mech_protect.png (air)")
    ap.add_argument("--label-prefix", default="Preview", help="Overlay label prefix on 3x2 grid")
    ap.add_argument("--gloss", action="store_true", help="Enable polished/silk clearcoat material simulation")
    ap.add_argument("--fast-preview", action="store_true", help="Ultra-fast draft 6-view preview (6 samples, low bounces, 640x360 tiles, skips saving .blend)")
    ap.add_argument("--engine", choices=["cycles", "eevee"], default="cycles", help="Render engine (default cycles; eevee for GPU-less draft preview)")
    ap.add_argument("--samples", type=int, default=48)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--closeup", default=None, help="Comma-separated safe_zone names (e.g. engine_deck,turret_top) or 'all' for high-res ortho closeups")
    ap.add_argument("--ruler", action="store_true", help="Overlay metric coordinate grid (meters) & safe_rect/safe_circle outlines on closeups")
    ap.add_argument("--closeup-size", type=int, default=1024, help="Square pixel resolution for ortho closeup renders")
    args = ap.parse_args(argv)

    if args.fast_preview:
        args.samples = min(args.samples, 6)
        if args.width == 1280 and args.height == 720:
            args.width, args.height = 640, 360
        if args.closeup_size == 1024:
            args.closeup_size = 640
        args.out_blend = None

    prof = json.loads(Path(args.profile).read_text(encoding="utf-8"))
    is_air = (prof.get("vehicle_type") == "air")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    final_dir = Path(args.final_dir)

    bpy.ops.wm.open_mainfile(filepath=prof["base_blend"])
    obj = bpy.data.objects.get(prof["mesh_name"]) or next(o for o in bpy.data.objects if o.type == 'MESH')

    # Map available *_c.png / *_a.png files by prefix stem (and base stem without _c/_a)
    tex_map = {}
    for p in final_dir.glob("*.png"):
        stem = p.stem.lower()
        img_loaded = bpy.data.images.load(str(p))
        tex_map[stem] = img_loaded
        if stem.endswith("_c") or stem.endswith("_a"):
            tex_map[stem[:-2]] = img_loaded

    default_phys = str(Path(prof["bake_dir"]) / ("air_mech_protect.png" if is_air else "body_phys_msk.png"))
    phys_path = args.phys_mask or default_phys
    img_phys = None
    if os.path.isfile(phys_path):
        img_phys = bpy.data.images.load(phys_path)
        img_phys.colorspace_settings.name = 'Non-Color'

    body_prefix = (prof.get("primary_groups", {}).get("body", {}).get("prefix") or "").lower()
    skip_glass_kw = ("glass", "canopy", "cockpit_glass", "flame", "afterburner", "hud")
    skip_ground_alpha_kw = ("net_", "optic_glass", "glass", "camo_net", "camouflage_net")
    matte_ground_acc_kw = ("bag_", "roll_", "fabric", "canvas", "phys_track", "track")
    alpha_sensitive_prefixes = {
        str(g.get("prefix") or "").lower()
        for g in (prof.get("alpha_sensitive_groups") or {}).values()
        if g.get("prefix")
    }

    for slot in obj.material_slots:
        m = slot.material
        if not m or not m.use_nodes:
            continue
        m_low = m.name.lower()
        if is_air and any(gk in m_low for gk in skip_glass_kw):
            continue
        if (not is_air) and (
            any(gk in m_low for gk in skip_ground_alpha_kw)
            or any(ap and ap in m_low for ap in alpha_sensitive_prefixes)
        ):
            continue
        nt = m.node_tree
        matched_main = False
        is_body = False
        is_matte_acc = any(mk in m_low for mk in matte_ground_acc_kw)
        for node in nt.nodes:
            if node.type == 'TEX_IMAGE' and node.image:
                nm = node.image.name.lower()
                if is_air and any(gk in nm for gk in skip_glass_kw):
                    continue
                if (not is_air) and (
                    any(gk in nm for gk in skip_ground_alpha_kw)
                    or any(ap and ap in nm for ap in alpha_sensitive_prefixes)
                ):
                    continue
                if "_n" in nm and not nm.endswith("_c.png") and not nm.endswith("_a.png"):
                    continue
                for stem, loaded_img in tex_map.items():
                    if stem in nm:
                        node.image = loaded_img
                        matched_main = True
                        if body_prefix and body_prefix in nm:
                            is_body = True
                        if any(mk in nm for mk in matte_ground_acc_kw):
                            is_matte_acc = True
                        break
        if matched_main and args.gloss and not is_matte_acc:
            for node in nt.nodes:
                if node.type == 'NORMAL_MAP' and 'Strength' in node.inputs:
                    # Soften raw gritty cast-armor / mud normal micro-noise under clearcoat so preview matches polished porcelain/gloss finish
                    node.inputs['Strength'].default_value = 0.34 if not is_air else 0.45
                if node.type == 'BSDF_PRINCIPLED':
                    for inp_name in ('Roughness', 'Metallic'):
                        if inp_name in node.inputs and node.inputs[inp_name].is_linked:
                            for lk in list(node.inputs[inp_name].links):
                                nt.links.remove(lk)
                    if is_body and img_phys is not None and not is_air:
                        t_phys = nt.nodes.new('ShaderNodeTexImage')
                        t_phys.image = img_phys
                        sep = nt.nodes.new('ShaderNodeSeparateColor')
                        nt.links.new(t_phys.outputs['Color'], sep.inputs['Color'])

                        mr_r = nt.nodes.new('ShaderNodeMapRange')
                        mr_r.inputs['To Min'].default_value = 0.18
                        mr_r.inputs['To Max'].default_value = 0.72
                        nt.links.new(sep.outputs['Red'], mr_r.inputs['Value'])
                        nt.links.new(mr_r.outputs['Result'], node.inputs['Roughness'])

                        mr_m = nt.nodes.new('ShaderNodeMapRange')
                        mr_m.inputs['To Min'].default_value = 0.28
                        mr_m.inputs['To Max'].default_value = 0.02
                        nt.links.new(sep.outputs['Red'], mr_m.inputs['Value'])
                        m_max = nt.nodes.new('ShaderNodeMath')
                        m_max.operation = 'MAXIMUM'
                        nt.links.new(mr_m.outputs['Result'], m_max.inputs[0])
                        m_hub = nt.nodes.new('ShaderNodeMath')
                        m_hub.operation = 'MULTIPLY'
                        nt.links.new(sep.outputs['Green'], m_hub.inputs[0])
                        m_hub.inputs[1].default_value = 0.85
                        nt.links.new(m_hub.outputs['Value'], m_max.inputs[1])
                        nt.links.new(m_max.outputs['Value'], node.inputs['Metallic'])

                        if 'Coat Weight' in node.inputs:
                            mr_c = nt.nodes.new('ShaderNodeMapRange')
                            mr_c.inputs['To Min'].default_value = 0.85
                            mr_c.inputs['To Max'].default_value = 0.0
                            nt.links.new(sep.outputs['Red'], mr_c.inputs['Value'])
                            nt.links.new(mr_c.outputs['Result'], node.inputs['Coat Weight'])
                        if 'Coat Roughness' in node.inputs:
                            node.inputs['Coat Roughness'].default_value = 0.05
                    elif is_air:
                        # Calibrated aircraft silk sheen (prevents over-blown specular glare on wings)
                        node.inputs['Metallic'].default_value = 0.16
                        node.inputs['Roughness'].default_value = 0.28
                        if 'Coat Weight' in node.inputs:
                            node.inputs['Coat Weight'].default_value = 0.45
                        if 'Coat Roughness' in node.inputs:
                            node.inputs['Coat Roughness'].default_value = 0.12
                    else:
                        node.inputs['Metallic'].default_value = 0.28
                        node.inputs['Roughness'].default_value = 0.18
                        if 'Coat Weight' in node.inputs:
                            node.inputs['Coat Weight'].default_value = 0.85
                        if 'Coat Roughness' in node.inputs:
                            node.inputs['Coat Roughness'].default_value = 0.05

    scene = bpy.context.scene
    if args.engine == "eevee":
        for eng in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
            try:
                scene.render.engine = eng
                break
            except Exception:
                pass
        if hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = max(4, min(16, args.samples))
    else:
        scene.render.engine = 'CYCLES'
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
                        break
                except Exception:
                    pass
        except Exception:
            scene.cycles.device = 'CPU'

        scene.cycles.samples = args.samples
        scene.cycles.use_denoising = True
        if args.fast_preview:
            scene.cycles.max_bounces = 2
            scene.cycles.diffuse_bounces = 1
            scene.cycles.glossy_bounces = 1
            scene.cycles.transmission_bounces = 1
            scene.cycles.volume_bounces = 0
            scene.cycles.transparent_max_bounces = 4
            scene.cycles.use_adaptive_sampling = False
            if hasattr(scene.render, "use_persistent_data"):
                scene.render.use_persistent_data = True
    scene.render.resolution_x = args.width
    scene.render.resolution_y = args.height
    scene.view_settings.view_transform = 'AgX'

    bg = scene.world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.30, 0.35, 0.44, 1.0)
        bg.inputs[1].default_value = 2.0

    # BBox-adaptive studio lighting & 6 camera angles
    c_vec = Vector(prof["bbox"]["center"])
    sz = Vector(prof["bbox"]["size"])
    span = max(sz.x, sz.y, sz.z)
    dist = span * (1.20 if is_air else 1.12)

    lights_cfg = [
        ("KeyStudioLight", 2600, span * 0.65, (0.98, 0.99, 1.0), Vector((dist * 0.72,  dist * 0.65, dist * 0.72))),
        ("RimStudioLight", 1900, span * 0.72, (0.86, 0.93, 1.0), Vector((-dist * 0.75, -dist * 0.58, dist * 0.62))),
    ]
    if is_air:
        lights_cfg.append(
            ("BellyStudioLight", 2200, span * 0.85, (0.92, 0.96, 1.0), Vector((0.0, 0.0, -dist * 0.88)))
        )

    for lname, energy, size, col, offset in lights_cfg:
        if lname not in bpy.data.objects:
            ld = bpy.data.lights.new(lname, type='AREA')
            ld.energy = energy
            ld.size = size
            ld.color = col
            lo = bpy.data.objects.new(lname, ld)
            bpy.context.collection.objects.link(lo)
            lo.location = c_vec + offset
            lo.rotation_euler = (c_vec - lo.location).to_track_quat('-Z', 'Y').to_euler()

    cam = scene.camera
    cam.data.lens = 46

    def aim(pos, tgt):
        cam.location = Vector(pos)
        cam.rotation_euler = (Vector(tgt) - Vector(pos)).to_track_quat('-Z', 'Y').to_euler()

    if is_air:
        tgt_mid = c_vec
        views = [
            ("01_front_left_hero.png",  f"{args.label_prefix} Air Front-Left 3/4",  tgt_mid + Vector(( dist * 0.66,  dist * 0.58,  dist * 0.24)), tgt_mid),
            ("02_rear_right_hero.png",  f"{args.label_prefix} Air Rear-Right Tail", tgt_mid + Vector((-dist * 0.68, -dist * 0.54,  dist * 0.22)), tgt_mid),
            ("03_top_planform.png",     f"{args.label_prefix} Top Planform (+Z)",   tgt_mid + Vector(( 0.0,         -0.01,         dist * 1.18)), tgt_mid),
            ("04_bottom_belly.png",     f"{args.label_prefix} Bottom Belly (-Z)",   tgt_mid + Vector(( 0.0,         -0.01,        -dist * 1.18)), tgt_mid),
            ("05_left_profile.png",     f"{args.label_prefix} Left Profile",        tgt_mid + Vector(( 0.0,          dist * 1.00,  dist * 0.03)), tgt_mid),
            ("06_right_profile.png",    f"{args.label_prefix} Right Profile",       tgt_mid + Vector(( 0.0,         -dist * 1.00,  dist * 0.03)), tgt_mid),
        ]
    else:
        tgt_mid = Vector((c_vec.x, 0.0, prof["bbox"]["min"][2] + sz.z * 0.42))
        views = [
            ("01_front_left_hero.png",  f"{args.label_prefix} Front-Left 3/4",  tgt_mid + Vector(( dist * 0.70,  dist * 0.58, dist * 0.22)), tgt_mid),
            ("02_front_right_hero.png", f"{args.label_prefix} Front-Right 3/4", tgt_mid + Vector(( dist * 0.70, -dist * 0.58, dist * 0.22)), tgt_mid),
            ("03_rear_chase.png",       f"{args.label_prefix} Rear Chase",      tgt_mid + Vector((-dist * 0.76,  dist * 0.06, dist * 0.22)), tgt_mid + Vector((-sz.x * 0.14, 0, 0))),
            ("04_left_side.png",        f"{args.label_prefix} Left Side",       tgt_mid + Vector((0.0,           dist * 0.96, dist * 0.02)), tgt_mid),
            ("05_right_side.png",       f"{args.label_prefix} Right Side",      tgt_mid + Vector((0.0,          -dist * 0.96, dist * 0.02)), tgt_mid),
            ("06_top_view.png",         f"{args.label_prefix} Top Overview",    tgt_mid + Vector((0.0,          -0.01,        dist * 1.18)), tgt_mid),
        ]

    for fn, _, pos, tgt in views:
        aim(pos, tgt)
        scene.render.filepath = str(out_dir / fn)
        bpy.ops.render.render(write_still=True)

    if args.out_blend:
        bpy.ops.wm.save_as_mainfile(filepath=args.out_blend)
        print("SAVED_INSPECT_BLEND:", args.out_blend)

    tile_w, tile_h = (640, 360) if args.fast_preview else (960, 540)
    grid = Image.new('RGB', (tile_w * 3, tile_h * 2), (16, 22, 34))
    draw = ImageDraw.Draw(grid)
    for idx, (fn, label, _, _) in enumerate(views):
        im = Image.open(out_dir / fn).convert('RGB')
        if im.size != (tile_w, tile_h):
            im = im.resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        cx = (idx % 3) * tile_w
        cy = (idx // 3) * tile_h
        grid.paste(im, (cx, cy))
        draw.rectangle([cx + 10, cy + 10, cx + min(tile_w - 10, 320), cy + 36], fill=(16, 24, 38))
        draw.text((cx + 18, cy + 16), label, fill=(225, 240, 255))

    grid_path = out_dir / f"{prof['unit_id']}_6view.png"
    grid.save(grid_path)
    print("RENDER_6VIEW_DONE:", grid_path)

    # Optional P2 Orthographic Zone Closeups + Metric Coordinate Ruler Grid
    if args.closeup:
        safe_zones = prof.get("safe_zones") or {}
        req = [z.strip() for z in args.closeup.split(",") if z.strip()]
        if req == ["all"]:
            req = list(safe_zones.keys())

        c_res = int(args.closeup_size)
        scene.render.resolution_x = c_res
        scene.render.resolution_y = c_res
        cam.data.type = 'ORTHO'
        corners = [
            Vector((x, y, z))
            for x in (prof["bbox"]["min"][0], prof["bbox"]["max"][0])
            for y in (prof["bbox"]["min"][1], prof["bbox"]["max"][1])
            for z in (prof["bbox"]["min"][2], prof["bbox"]["max"][2])
        ]

        def _draw_metric_ruler(img_path, out_ruler_path, zname, zi, cu, cv, span_m):
            im = Image.open(img_path).convert("RGBA")
            ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
            dr = ImageDraw.Draw(ov)
            S = im.size[0]
            u_min_v, u_max_v = cu - span_m * 0.5, cu + span_m * 0.5
            v_min_v, v_max_v = cv - span_m * 0.5, cv + span_m * 0.5

            def to_px(u_m, v_m):
                px = (u_m - u_min_v) / span_m * S
                py = (v_max_v - v_m) / span_m * S
                return px, py

            # Metric grid lines (0.25m minor, 0.5m major)
            step = 0.25 if span_m <= 4.5 else (0.5 if span_m <= 10.0 else 1.0)
            import math
            u_start = math.floor(u_min_v / step) * step
            u_cur = u_start
            while u_cur <= u_max_v + 1e-6:
                px, _ = to_px(u_cur, cv)
                is_maj = abs((u_cur / (step * 2.0)) - round(u_cur / (step * 2.0))) < 0.05
                col = (255, 255, 255, 115) if is_maj else (255, 255, 255, 48)
                dr.line([(px, 0), (px, S)], fill=col, width=1)
                if is_maj and 28 <= px <= S - 48:
                    dr.rectangle([px + 2, S - 24, px + 54, S - 6], fill=(12, 18, 28, 175))
                    dr.text((px + 5, S - 21), f"{u_cur:+.1f}m", fill=(230, 245, 255, 240))
                u_cur += step

            v_start = math.floor(v_min_v / step) * step
            v_cur = v_start
            while v_cur <= v_max_v + 1e-6:
                _, py = to_px(cu, v_cur)
                is_maj = abs((v_cur / (step * 2.0)) - round(v_cur / (step * 2.0))) < 0.05
                col = (255, 255, 255, 115) if is_maj else (255, 255, 255, 48)
                dr.line([(0, py), (S, py)], fill=col, width=1)
                if is_maj and 36 <= py <= S - 36:
                    dr.rectangle([6, py - 14, 60, py + 4], fill=(12, 18, 28, 175))
                    dr.text((10, py - 11), f"{v_cur:+.1f}m", fill=(230, 245, 255, 240))
                v_cur += step

            # Overlay safe_rect (cyan) & safe_circle (magenta)
            sr = zi.get("safe_rect")
            if sr:
                x0, y1 = to_px(sr["u_min"], sr["v_min"])
                x1, y0 = to_px(sr["u_max"], sr["v_max"])
                dr.rectangle([x0, y0, x1, y1], outline=(0, 235, 255, 220), width=3)
            sc = zi.get("safe_circle")
            if sc:
                cx_p, cy_p = to_px(sc["center_u"], sc["center_v"])
                r_p = sc["max_radius"] / span_m * S
                dr.ellipse([cx_p - r_p, cy_p - r_p, cx_p + r_p, cy_p + r_p], outline=(255, 72, 178, 235), width=3)
                dr.line([(cx_p - 8, cy_p), (cx_p + 8, cy_p)], fill=(255, 72, 178, 235), width=2)
                dr.line([(cx_p, cy_p - 8), (cx_p, cy_p + 8)], fill=(255, 72, 178, 235), width=2)

            # Header legend banner
            dr.rectangle([0, 0, S, 34], fill=(12, 18, 28, 200))
            legend = f"CLOSEUP [{zname}]  Ortho Span={span_m:.2f}m  |  Cyan=safe_rect  Magenta=safe_circle  |  Horizontal=U  Vertical=V"
            dr.text((14, 10), legend, fill=(235, 245, 255, 255))

            Image.alpha_composite(im, ov).convert("RGB").save(str(out_ruler_path))

        for zname in req:
            zi = safe_zones.get(zname)
            if not zi:
                print(f"WARN: Closeup zone '{zname}' not in safe_zones; skipping.")
                continue
            tu = Vector(zi["frame"]["t_u"]).normalized()
            tv = Vector(zi["frame"]["t_v"]).normalized()
            np_v = Vector(zi["frame"]["n_proj"]).normalized()
            vb = zi["valid_bbox"]
            cu = 0.5 * (float(vb["u_min"]) + float(vb["u_max"]))
            cv = 0.5 * (float(vb["v_min"]) + float(vb["v_max"]))
            span_m = max(0.8, max(float(vb["width"]), float(vb["height"])) * 1.22)
            n_max = max(c.dot(np_v) for c in corners) + span_m * 1.2 + 2.0

            # Exact right-handed ortho camera matrix (columns: +X=T_u, +Y=T_v, +Z=N_proj)
            rot_m = Matrix((
                (tu.x, tv.x, np_v.x),
                (tu.y, tv.y, np_v.y),
                (tu.z, tv.z, np_v.z),
            ))
            cam.location = tu * cu + tv * cv + np_v * n_max
            cam.rotation_euler = rot_m.to_euler()
            cam.data.ortho_scale = span_m

            c_path = out_dir / f"closeup_{zname}.png"
            scene.render.filepath = str(c_path)
            bpy.ops.render.render(write_still=True)
            print(f"RENDER_CLOSEUP_DONE: {c_path}")
            if args.ruler:
                r_path = out_dir / f"closeup_{zname}_ruler.png"
                _draw_metric_ruler(c_path, r_path, zname, zi, cu, cv, span_m)
                print(f"RENDER_CLOSEUP_RULER_DONE: {r_path}")


if __name__ == "__main__":
    main()
