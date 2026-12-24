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
from mathutils import Vector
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
    ap.add_argument("--samples", type=int, default=48)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args(argv)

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

    grid = Image.new('RGB', (960 * 3, 540 * 2), (16, 22, 34))
    draw = ImageDraw.Draw(grid)
    for idx, (fn, label, _, _) in enumerate(views):
        im = Image.open(out_dir / fn).convert('RGB').resize((960, 540), Image.Resampling.LANCZOS)
        cx = (idx % 3) * 960
        cy = (idx // 3) * 540
        grid.paste(im, (cx, cy))
        draw.rectangle([cx + 12, cy + 12, cx + 320, cy + 40], fill=(16, 24, 38))
        draw.text((cx + 22, cy + 19), label, fill=(225, 240, 255))

    grid_path = out_dir / f"{prof['unit_id']}_6view.png"
    grid.save(grid_path)
    print("RENDER_6VIEW_DONE:", grid_path)


if __name__ == "__main__":
    main()
