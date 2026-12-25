"""
Declarative 3D Air Ordnance (Missiles / Drop Tanks / Pods / Guided Bombs) Skin Engine (paint_wt_ordnance.py).

Full end-to-end pipeline for War Thunder aircraft custom ordnance skins:
  1. Auto-discovers ALL missiles, drop tanks, targeting pods & bombs for any aircraft
     directly from `aces.vromfs.bin` (`gamedata/flightmodels/<unit>.blk` -> weapon BLKs -> `mesh:t`)
     and optional `template_<unit>/<unit>.blk`.
  2. Auto-unpacks LOD 0 3D glTF + native `_c.png` / `_n_normal.png` / `_n_metal_rough.png`
     from `content/base/res/aces.grp` (with fallback to `aircrafts.grp` / aircraft `.grp`).
  3. Profiles every 3D mesh in Blender to measure exact longitudinal axis, nose direction,
     cylindrical body radius vs cruciform fin span, UV mirror overlap, and REAL independent
     albedo/normal texture prefixes (automatically solving mismatches such as
     `us_aim_120b_missile_c*` + `us_aim_120_missile_n*`, or `fr_mbda_mica_em_missile` using
     `fr_mbda_mica_ir_missile_c*`).
  4. Emits human- & LLM-friendly `ordnance_spec.json` (4 built-in styles linked to the
     aircraft's `design_blueprint.json`, custom axial color rings, dual-sided non-mirrored
     stencil text, cylindrical wrap artwork/emblem strips, and IR-seeker glass protection).
  5. Bakes pixel-exact 3D cylindrical + radial-fin zones & 3D AO via Blender Cycles GPU,
     preserves native rivets/screws via pure-normal extraction + multi-zone PBR `_n.dds`,
     renders a labelled multi-ordnance showcase board (`--render-preview`), and safely
     merges DX9 `A8R8G8B8` `.dds` + `replace_tex{}` into the aircraft's `UserSkins` folder
     ONLY when `--deploy` is explicitly passed.

Usage:
  1. Auto-discover, unpack & generate starter ordnance_spec.json:
     python paint_wt_ordnance.py --init-spec --unit mirage_2000_5ei --blueprint sigrika_blueprint.json --out ordnance_spec.json
  2. Bake, composite & render multi-ordnance showcase preview (UserSkins untouched):
     python paint_wt_ordnance.py --spec ordnance_spec.json --render-preview
  3. Incrementally deploy DX9 .dds & merge into aircraft <unit_id>.blk:
     python paint_wt_ordnance.py --spec ordnance_spec.json --deploy --skin-dir "<UserSkins/skin>"
"""

import argparse
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


# ======================== 4 套内置导弹/挂载涂装风格 ========================
ORDNANCE_STYLES = {
    "itasha_theme": {
        "label": "痛机配套风",
        "desc": "主弹体承接战机主/辅色 + 双色战术识别环 + 弹身纵向定制文字/贴花 + 撞色翼尖",
        "default_pbr": "air_itasha_silk",
        "fin_mode": "two_tone_tip",
        "body_split": "dual_clean",
        "bands": [
            {"t0": 0.76, "t1": 0.79, "color": "accent_stripe"},
            {"t0": 0.72, "t1": 0.735, "color": "trim_highlight"},
            {"t0": 0.16, "t1": 0.19, "color": "dark_frame"},
        ],
    },
    "racing_astral": {
        "label": "星轨竞速风",
        "desc": "高光清漆弹体 + 贯通流线色带与香槟金细环 + 锻造深色金属弹翼与撞色翼尖",
        "default_pbr": "gloss_metallic",
        "fin_mode": "dark_tip_accent",
        "body_split": "longitudinal_stripe",
        "bands": [
            {"t0": 0.80, "t1": 0.82, "color": "trim_highlight"},
            {"t0": 0.74, "t1": 0.77, "color": "accent_stripe"},
            {"t0": 0.20, "t1": 0.22, "color": "trim_highlight"},
        ],
    },
    "tactical_stencil": {
        "label": "写实战术改色风",
        "desc": "低可视/主体军标底色 + 真实航空黄/棕/蓝战术环 + 清晰工业警示铭文 + 半哑吸波质感",
        "default_pbr": "air_stealth_ram",
        "fin_mode": "solid_dark",
        "body_split": "solid_clean",
        "bands": [
            {"t0": 0.74, "t1": 0.77, "color": "#E2B834"},
            {"t0": 0.34, "t1": 0.37, "color": "#7C4D32"},
            {"t0": 0.15, "t1": 0.17, "color": "dark_frame"},
        ],
    },
    "stealth_mecha": {
        "label": "暗夜黑金机甲风",
        "desc": "曜石碳黑主弹体 + 高对比主题切环与翼缘高亮边 + 阳极氧化钛金舵面",
        "default_pbr": "anodized_titanium",
        "fin_mode": "dark_tip_accent",
        "body_split": "stealth_dark",
        "bands": [
            {"t0": 0.78, "t1": 0.805, "color": "accent_stripe"},
            {"t0": 0.68, "t1": 0.695, "color": "trim_highlight"},
            {"t0": 0.22, "t1": 0.24, "color": "accent_stripe"},
        ],
    },
}


def _hex_to_rgb(h):
    h = str(h).strip().lstrip("#")
    if len(h) == 6:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    raise ValueError(f"Invalid hex color: {h}")


def _resolve_color_rgb(val, palette_rgb, default=(220, 226, 234)):
    if val is None:
        return default
    if isinstance(val, str):
        if val in palette_rgb:
            return tuple(palette_rgb[val])
        if val.startswith("#") or len(val) == 6:
            return _hex_to_rgb(val)
        return default
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        if max(val[:3]) <= 1.0:
            return tuple(int(round(c * 255)) for c in val[:3])
        return tuple(int(round(c)) for c in val[:3])
    return default


def _rgb_to_srgb_linear(rgb):
    out = []
    for c in rgb[:3]:
        s = max(0.0, min(1.0, float(c) / 255.0))
        lin = s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4
        out.append(lin)
    return (out[0], out[1], out[2], 1.0)


def _load_font(size):
    cands = [
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for p in cands:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _wt_cat(wt_unpack, vromfs, inner_path):
    res = subprocess.run(
        [wt_unpack, "cat", f"{vromfs}:{inner_path.lower()}"],
        capture_output=True, text=True, encoding="utf-8", errors="ignore", check=False
    )
    return res.stdout if res.returncode == 0 else ""


def _list_grp_models(wt_unpack, grp_path):
    if not grp_path or not os.path.isfile(grp_path):
        return set()
    res = subprocess.run([wt_unpack, "grp", grp_path], capture_output=True, text=True, encoding="utf-8", errors="ignore", check=False)
    if res.returncode != 0:
        return set()
    names = set()
    for line in res.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3:
            names.add(parts[-1])
    return names


def _classify_ordnance(blk_path, blk_text, mesh_name):
    pl = (blk_path + " " + mesh_name).lower()
    tl = blk_text.lower()
    if "drop_tank" in pl or "fuel_tank" in pl:
        return "drop_tank"
    if "pod" in pl or "litening" in pl or "damocles" in pl or "lantirn" in pl or "targeting" in pl:
        return "pod"
    if "bombguns/" in pl or "_mk_8" in pl or "gbu_" in pl or "kab_" in pl or "fab_" in pl or "bomb" in pl:
        return "bomb"
    if "guidance" in tl and ('"ir"' in tl or "irst" in tl or "infrared" in tl):
        return "missile_ir"
    if any(k in pl for k in ("aim9", "aim_9", "magic", "mica_ir", "aam3", "aam_3", "r_73", "r_60", "pl_5", "pl_8", "iris", "python", "asraam")):
        return "missile_ir"
    if any(k in pl for k in ("agm_", "kh_", "maverick", "as_30", "hellfire", "vikhr", "harm")):
        return "missile_agm"
    return "missile_radar"


def _pretty_ordnance_name(mesh_name, blk_path):
    stem = Path(blk_path).stem if blk_path else mesh_name
    stem = re.sub(r'_(default|ejection|f_15|left_wing|right_wing|fuse|mirage_2000.*)$', '', stem, flags=re.IGNORECASE)
    stem = re.sub(r'^(us|su|fr|jp|cn|uk|de|it|sw|il)_', '', stem, flags=re.IGNORECASE)
    return stem.upper().replace("_", "-")


def _discover_aircraft_ordnance(game_dir, wt_unpack, unit_id, include_bombs=True, include_tanks=True):
    """
    Auto-discovers all missiles, drop tanks, pods & bombs carried by <unit_id>
    from aces.vromfs.bin:gamedata/flightmodels/<unit_id>.blk.
    """
    vromfs = os.path.join(game_dir, "aces.vromfs.bin")
    if not os.path.isfile(vromfs):
        raise SystemExit(f"ERROR: aces.vromfs.bin not found in {game_dir}")

    fm_txt = _wt_cat(wt_unpack, vromfs, f"gamedata/flightmodels/{unit_id}.blk")
    if not fm_txt:
        raise SystemExit(f"ERROR: Flightmodel BLK not found in aces.vromfs.bin for unit '{unit_id}'")

    raw_blks = re.findall(r'blk:t\s*=\s*"(gamedata/weapons/[^"]+\.blk)"', fm_txt, flags=re.IGNORECASE)
    skip_kw = ("countermeasure", "dummy_weapon", "cannon", "flare", "chaff", "booster")

    # Resolve container BLKs (mer_*/ter_*) to inner ordnance BLKs
    weapon_blks = []
    seen_blk = set()
    for rb in raw_blks:
        rl = rb.lower()
        bname = Path(rl).name
        if any(sk in bname for sk in skip_kw) or bname.startswith("gun"):
            continue
        if rl in seen_blk:
            continue
        seen_blk.add(rl)
        if "/containers/" in rl:
            ctxt = _wt_cat(wt_unpack, vromfs, rl)
            inner = re.findall(r'blk:t\s*=\s*"(gamedata/weapons/[^"]+\.blk)"', ctxt, flags=re.IGNORECASE)
            for ib in inner:
                il = ib.lower()
                ibname = Path(il).name
                if il not in seen_blk and not any(sk in ibname for sk in skip_kw) and not ibname.startswith("gun"):
                    seen_blk.add(il)
                    weapon_blks.append(il)
        else:
            weapon_blks.append(rl)

    # Extract mesh names and deduplicate by mesh
    aces_grp = os.path.join(game_dir, "content", "base", "res", "aces.grp")
    air_grp = os.path.join(game_dir, "content", "base", "res", "aircrafts.grp")
    aces_models = _list_grp_models(wt_unpack, aces_grp)
    air_models = _list_grp_models(wt_unpack, air_grp)

    # Also locate aircraft-specific .grp fallback
    unit_grps = []
    parts = unit_id.split("_")
    for tok in [unit_id, "_".join(parts[:2]) if len(parts) >= 2 else unit_id, parts[0]]:
        if len(tok) >= 3:
            for g in glob.glob(os.path.join(game_dir, "content", "**", "aircrafts", f"*{tok}*.grp"), recursive=True):
                if g not in unit_grps and "_logic" not in g.lower() and "_xray" not in g.lower():
                    unit_grps.append(g)
    unit_grp_cache = {g: _list_grp_models(wt_unpack, g) for g in unit_grps[:3]}

    discovered = {}
    for wb in weapon_blks:
        wtxt = _wt_cat(wt_unpack, vromfs, wb)
        if not wtxt:
            continue
        m_mesh = re.search(r'mesh:t\s*=\s*"([^"]+)"', wtxt)
        if not m_mesh:
            continue
        mesh = m_mesh.group(1).strip()
        if mesh in discovered:
            continue

        cat = _classify_ordnance(wb, wtxt, mesh)
        if cat == "bomb" and not include_bombs:
            continue
        if cat == "drop_tank" and not include_tanks:
            continue

        grp_found = None
        if mesh in aces_models:
            grp_found = aces_grp
        elif mesh in air_models:
            grp_found = air_grp
        else:
            for gpath, mset in unit_grp_cache.items():
                if mesh in mset:
                    grp_found = gpath
                    break

        if not grp_found:
            continue

        discovered[mesh] = {
            "mesh": mesh,
            "display_name": _pretty_ordnance_name(mesh, wb),
            "category": cat,
            "weapon_blk": wb,
            "grp_path": grp_found,
        }

    # Sort nicely: radar missiles -> IR missiles -> AGMs -> drop tanks -> pods -> bombs
    order = {"missile_radar": 0, "missile_ir": 1, "missile_agm": 2, "drop_tank": 3, "pod": 4, "bomb": 5}
    return sorted(discovered.values(), key=lambda x: (order.get(x["category"], 9), x["display_name"]))


def _load_palette(spec):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_skin_toolkit import load_design_blueprint

    palette_rgb = {
        "primary_base": (235, 240, 246),
        "secondary_panel": (164, 198, 228),
        "dark_frame": (32, 40, 54),
        "accent_stripe": (78, 178, 224),
        "trim_highlight": (222, 196, 138),
    }
    pbr_calibrated = None
    bp_path = spec.get("blueprint_path")
    if bp_path and os.path.isfile(bp_path):
        bp = load_design_blueprint(bp_path)
        palette_rgb.update(bp["colors_rgb"])
        pbr_calibrated = bp.get("pbr_calibrated")

    ov = spec.get("palette_override") or {}
    for k in list(palette_rgb.keys()):
        if ov.get(k) is not None:
            palette_rgb[k] = _resolve_color_rgb(ov[k], palette_rgb, palette_rgb[k])
    return palette_rgb, pbr_calibrated


def _render_cylindrical_decal_strip(item, palette_rgb, out_c_path, out_m_path, W=2048, H=1024):
    """
    Renders a dual-sided, orientation-corrected cylindrical wrap strip (W x H):
      - X in [0..W] maps to axial progress t in [0..1] (tail=0 -> nose=1)
      - Top half (Y in [0..H/2], mapped to +Y Left side of missile): text reads nose-to-tail (flipped X so upright from +Y!)
      - Bottom half (Y in [H/2..H], mapped to -Y Right side of missile): text reads tail-to-nose (upright from -Y!)
    Automatically handles both custom stencil text and wrap_image emblems with soft feathering.
    """
    stencil_text = (item.get("stencil_text") or "").strip()
    wrap_img_path = item.get("wrap_image")
    has_img = bool(wrap_img_path and os.path.isfile(wrap_img_path))
    if not stencil_text and not has_img:
        return False

    canvas_c = Image.new("RGB", (W, H), palette_rgb["primary_base"])
    canvas_m = Image.new("L", (W, H), 0)

    def _draw_side_band(is_left_side):
        """Build a 1024x320 horizontal side strip oriented upright for the viewer, then place into top/bottom half."""
        band_w = W
        band_h = H // 2
        sc_rgba = Image.new("RGBA", (band_w, band_h), (0, 0, 0, 0))

        # 1. Optional wrap artwork / emblem panel
        if has_img:
            wt0, wt1 = item.get("wrap_t_range") or [0.24, 0.64]
            wt0, wt1 = max(0.05, float(wt0)), min(0.92, float(wt1))
            im = Image.open(wrap_img_path).convert("RGBA")
            slot_w = max(32, int(round((wt1 - wt0) * band_w)))
            slot_h = int(round(band_h * float(item.get("wrap_height_ratio", 0.72))))
            wrap_mode = str(item.get("wrap_mode") or "side_emblem").lower()

            if wrap_mode == "full_wrap":
                nw, nh = slot_w, slot_h
                im_r = im.resize((nw, nh), Image.Resampling.LANCZOS)
            else:
                # Aspect-locked fit inside slot
                ar = im.size[0] / max(1.0, im.size[1])
                if slot_w / max(1.0, slot_h) > ar:
                    nh = slot_h
                    nw = max(16, int(round(nh * ar)))
                else:
                    nw = slot_w
                    nh = max(16, int(round(nw / ar)))
                im_r = im.resize((nw, nh), Image.Resampling.LANCZOS)

            # Soft super-ellipse feathering
            arr = np.array(im_r, dtype=np.float32)
            ih, iw = arr.shape[:2]
            yy, xx = np.mgrid[0:ih, 0:iw].astype(np.float32)
            dist = (np.abs((xx / iw - 0.5) / 0.48) ** 4 + np.abs((yy / ih - 0.5) / 0.48) ** 4) ** 0.25
            feath = float(item.get("wrap_feather", 0.22))
            al = np.clip((1.0 - dist) / max(feath, 0.02), 0.0, 1.0)
            al = al * al * (3.0 - 2.0 * al) * float(item.get("wrap_opacity", 0.92))
            arr[:, :, 3] *= al
            im_f = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGBA")

            cx = int(round(0.5 * (wt0 + wt1) * band_w))
            if is_left_side:
                # Looking from +Y (left): nose (t=1) is on the viewer's LEFT -> mirror x coordinate around W/2
                cx_draw = band_w - cx
            else:
                cx_draw = cx
            px = max(0, min(band_w - nw, cx_draw - nw // 2))
            py = (band_h - nh) // 2
            sc_rgba.alpha_composite(im_f, (px, py))

        # 2. Optional crisp stencil text along fuselage
        if stencil_text:
            st0, st1 = item.get("stencil_t_range") or [0.26, 0.64]
            st0, st1 = max(0.08, float(st0)), min(0.88, float(st1))
            box_w = max(64, int(round((st1 - st0) * band_w)))
            txt_col = _resolve_color_rgb(item.get("stencil_color"), palette_rgb, palette_rgb["dark_frame"])
            outline_col = _resolve_color_rgb(item.get("stencil_outline"), palette_rgb, palette_rgb["primary_base"])

            # Auto-fit font size to box_w & band height
            fsize = int(band_h * 0.24)
            font = _load_font(fsize)
            dr = ImageDraw.Draw(sc_rgba)
            while fsize > 16:
                font = _load_font(fsize)
                bb = dr.textbbox((0, 0), stencil_text, font=font)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
                if tw <= box_w * 0.92 and th <= band_h * 0.34:
                    break
                fsize = int(fsize * 0.88)

            bb = dr.textbbox((0, 0), stencil_text, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            cx = int(round(0.5 * (st0 + st1) * band_w))
            cx_draw = (band_w - cx) if is_left_side else cx
            tx = max(8, min(band_w - tw - 8, cx_draw - tw // 2))
            # If wrap_image is present, place stencil slightly offset below center; else dead-center
            ty = int(band_h * (0.68 if has_img else 0.50)) - th // 2
            # Subtle backing halo for readability over any paint value
            for ox, oy in ((-2, 0), (2, 0), (0, -2), (0, 2), (-1, -1), (1, 1)):
                dr.text((tx + ox, ty + oy), stencil_text, font=font, fill=(*outline_col, 170))
            dr.text((tx, ty), stencil_text, font=font, fill=(*txt_col, 255))

        # Transform viewer-upright strip back into cylindrical shader coordinates (X = t in [0..1])
        # Shader ang = atan2(o0, o1) mapped [-pi..+pi] -> v in [0..1] (Blender v=0 is bottom of PNG, v=1 is top):
        #   - Right side (-Y, ang in [-pi..0] -> v in [0..0.5], PNG bottom half): Z=+r is at v=0.5 (top of half), Z=-r at v=0 (bottom) -> ALREADY UPRIGHT!
        #   - Left side  (+Y, ang in [0..+pi] -> v in [0.5..1.0], PNG top half): Z=+r is at v=0.5 (bottom of half), Z=-r at v=1 (top) -> needs BOTH flip X & flip Y!
        if is_left_side:
            sc_rgba = sc_rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT).transpose(Image.Transpose.FLIP_TOP_BOTTOM)

        return sc_rgba

    # Left half (+Y, ang_norm in [0.5..1.0] -> PNG top half y in [0..H/2])
    # Right half (-Y, ang_norm in [0.0..0.5] -> PNG bottom half y in [H/2..H])
    # Note: Blender UV v=0 is bottom of PNG, v=1 is top of PNG!
    left_strip = _draw_side_band(is_left_side=True)
    right_strip = _draw_side_band(is_left_side=False)

    # Paste into full canvas (fill transparent RGB with primary_base to avoid bilinear halo)
    full_rgba = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    full_rgba.paste(left_strip, (0, 0))
    full_rgba.paste(right_strip, (0, H // 2))

    arr = np.array(full_rgba, dtype=np.uint8)
    rgb = arr[:, :, :3]
    al = arr[:, :, 3]
    fill = np.array(palette_rgb["primary_base"], dtype=np.uint8)
    rgb_clean = np.where(al[:, :, None] > 4, rgb, fill[None, None, :])

    Image.fromarray(rgb_clean, "RGB").save(str(out_c_path))
    Image.fromarray(al, "L").save(str(out_m_path))
    return True


def _cmd_init_spec(args):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env

    env = resolve_env(game_dir=args.game_dir, work_dir=args.work_dir, blender_exe=args.blender_exe, wt_unpack_exe=args.wt_unpack_exe)
    game_dir = env["game_dir"]
    work_dir = Path(env["work_dir"])
    blender_exe = env["blender_exe"]
    wt_unpack = env["wt_unpack_exe"]

    if not game_dir or not os.path.isdir(game_dir):
        raise SystemExit("ERROR: War Thunder game_dir not found.")
    if not wt_unpack or not os.path.isfile(wt_unpack):
        raise SystemExit("ERROR: wt-unpack executable not found.")
    if not blender_exe or not os.path.isfile(blender_exe):
        raise SystemExit("ERROR: Blender executable not found.")

    unit_id = args.unit
    discovered = _discover_aircraft_ordnance(
        game_dir, wt_unpack, unit_id,
        include_bombs=(not args.missiles_only),
        include_tanks=(not args.missiles_only),
    )

    if args.filter:
        toks = [t.strip().lower() for t in args.filter.split(",") if t.strip()]
        discovered = [
            d for d in discovered
            if any(t in d["mesh"].lower() or t in d["display_name"].lower() or t in d["category"].lower() for t in toks)
        ]

    if not discovered:
        raise SystemExit(f"ERROR: No matching ordnance found for unit '{unit_id}' (filter={args.filter}).")

    ord_root = work_dir / "ordnance"
    ord_root.mkdir(parents=True, exist_ok=True)

    # Unpack each discovered ordnance LOD 0 glTF + raw textures
    unpacked_items = []
    for item in discovered:
        mesh = item["mesh"]
        mdir = ord_root / mesh
        mdir.mkdir(parents=True, exist_ok=True)
        gltf_p = mdir / f"{mesh}.gltf"
        if args.force_unpack or not gltf_p.is_file():
            print(f"UNPACKING ORDNANCE: {mesh} from {Path(item['grp_path']).name}")
            res = subprocess.run(
                [wt_unpack, "model", "--game", game_dir, "--lod", "0", "-o", str(mdir), item["grp_path"], mesh],
                capture_output=True, text=True, check=False
            )
            if res.returncode != 0 or not gltf_p.is_file():
                print(f"WARN: Failed to unpack {mesh}; skipping.")
                continue
        item["gltf_path"] = str(gltf_p)
        item["model_dir"] = str(mdir)
        unpacked_items.append(item)

    if not unpacked_items:
        raise SystemExit("ERROR: Failed to unpack any ordnance glTF models.")

    # Profile all unpacked ordnance meshes in a single fast Blender call
    prof_in = ord_root / f"_profile_in_{unit_id}.json"
    prof_out = ord_root / f"_profile_out_{unit_id}.json"
    prof_in.write_text(json.dumps(unpacked_items, ensure_ascii=False, indent=2), encoding="utf-8")

    b_cmd = [
        blender_exe, "-b", "--python", str(Path(__file__).resolve()), "--",
        "--blender-profile",
        "--profile-in", str(prof_in),
        "--profile-out", str(prof_out),
    ]
    res = subprocess.run(b_cmd, check=False)
    if res.returncode != 0 or not prof_out.is_file():
        raise SystemExit(f"ERROR: Blender ordnance profiler exited with code {res.returncode}")

    profiled = json.loads(prof_out.read_text(encoding="utf-8"))

    # Build clean declarative ordnance_spec.json
    style_key = args.style if args.style in ORDNANCE_STYLES else "itasha_theme"
    st_cfg = ORDNANCE_STYLES[style_key]
    pbr_key = args.pbr_preset or st_cfg["default_pbr"]
    if args.blueprint and os.path.isfile(args.blueprint):
        bp = json.loads(Path(args.blueprint).read_text(encoding="utf-8-sig"))
        if not args.pbr_preset:
            pbr_key = bp.get("selected", {}).get("pbr_preset", pbr_key)

    skin_name = args.skin_name or f"{unit_id}_custom"
    spec_items = []
    for p in profiled:
        cat = p["category"]
        nose_mode = (
            "ir_glass" if cat == "missile_ir"
            else ("radome_dark" if cat in ("missile_radar", "missile_agm")
                  else ("tank_nose_accent" if cat == "drop_tank" else "pod_lens"))
        )
        bands = [dict(b) for b in st_cfg["bands"]]
        if cat == "drop_tank":
            bands = [
                {"t0": 0.76, "t1": 0.79, "color": "accent_stripe"},
                {"t0": 0.20, "t1": 0.23, "color": "trim_highlight"},
            ]
        elif cat == "bomb":
            bands = [
                {"t0": 0.76, "t1": 0.80, "color": "#E2B834"},
                {"t0": 0.24, "t1": 0.27, "color": "accent_stripe"},
            ]

        spec_items.append({
            "mesh": p["mesh"],
            "display_name": p["display_name"],
            "category": cat,
            "enabled": True,
            "gltf_path": p["gltf_path"],
            "model_dir": p["model_dir"],
            "geometry": p["geometry"],
            "texture_slots": p["texture_slots"],
            "style": style_key,
            "nose_mode": nose_mode,
            "fin_mode": st_cfg["fin_mode"],
            "bands": bands,
            "stencil_text": f"{args.stencil_prefix} // {p['display_name']}" if args.stencil_prefix else p["display_name"],
            "stencil_t_range": [0.26, 0.64],
            "stencil_color": "dark_frame",
            "wrap_image": str(Path(args.wrap_image).resolve()) if args.wrap_image else None,
            "wrap_t_range": [0.24, 0.64],
            "wrap_mode": "side_emblem",
            "wrap_opacity": 0.90,
        })

    spec = {
        "schema_version": "1.0",
        "unit_id": unit_id,
        "skin_name": skin_name,
        "blueprint_path": str(Path(args.blueprint).resolve()) if args.blueprint else None,
        "style": style_key,
        "pbr_preset": pbr_key,
        "palette_override": {},
        "items": spec_items,
    }
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"INIT_ORDNANCE_SPEC_OK: {out_p} (unit={unit_id}, items={len(spec_items)})")
    for it in spec_items:
        ts = it["texture_slots"]
        print(f"  - {it['display_name']:14s} [{it['category']:13s}] mesh={it['mesh']} | albedo={ts['albedo_prefix']}_{ts['albedo_suffix']} | normal={ts['normal_prefix']}_n")


def _run_blender_profile(args):
    import bpy
    from mathutils import Vector

    items = json.loads(Path(args.profile_in).read_text(encoding="utf-8-sig"))
    out_list = []

    for it in items:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=it["gltf_path"])
        meshes = [o for o in bpy.data.objects if o.type == 'MESH']
        if not meshes:
            continue
        obj = max(meshes, key=lambda o: len(o.data.polygons))
        mw = obj.matrix_world
        pts = [mw @ Vector(v.co) for v in obj.data.vertices]
        arr = np.array([[p.x, p.y, p.z] for p in pts], dtype=np.float32)
        mn = arr.min(axis=0)
        mx = arr.max(axis=0)
        sz = mx - mn

        # Detect longitudinal main axis (usually X=0)
        axis_idx = int(np.argmax(sz))
        other = [i for i in range(3) if i != axis_idx]
        l_min, l_max = float(mn[axis_idx]), float(mx[axis_idx])
        length = max(0.05, l_max - l_min)

        # Detect nose direction (+1 vs -1): compare median radius at extreme 3% tips!
        # Nose cones always taper to a sharp point (r -> 0), whereas tail exhaust nozzles stay open (r ~ 0.5-0.9*r_body),
        # making this immune to front canards (Magic-2) and rear tail fins (MICA-EM).
        c_o0 = 0.5 * (mn[other[0]] + mx[other[0]])
        c_o1 = 0.5 * (mn[other[1]] + mx[other[1]])
        rr = np.sqrt((arr[:, other[0]] - c_o0) ** 2 + (arr[:, other[1]] - c_o1) ** 2)
        t_raw = (arr[:, axis_idx] - l_min) / length

        r_hi = float(np.percentile(rr[t_raw > 0.965], 50)) if (t_raw > 0.965).sum() >= 6 else 1.0
        r_lo = float(np.percentile(rr[t_raw < 0.035], 50)) if (t_raw < 0.035).sum() >= 6 else 1.0
        nose_sign = 1 if r_hi <= r_lo else -1

        mid_mask = (t_raw >= 0.35) & (t_raw <= 0.65)
        r_body = float(np.percentile(rr[mid_mask], 50)) if mid_mask.sum() > 20 else float(np.median(rr))
        r_max = float(rr.max())

        # Extract exact real albedo & normal texture prefixes from glTF material slots
        glass_kw = ("glass", "optic", "lens", "seeker_glass", "transparent")
        paint_slots = []
        glass_slots = []
        albedo_prefix, albedo_suffix, normal_prefix = None, "c", None
        tex_size = [1024, 1024]

        for si, slot in enumerate(obj.material_slots):
            m = slot.material
            if not m or not m.use_nodes:
                continue
            ml = m.name.lower()
            texs = [n.image for n in m.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image]
            tnames = [im.name for im in texs]
            if any(gk in ml for gk in glass_kw) or any(any(gk in tn.lower() for gk in glass_kw) for tn in tnames):
                glass_slots.append(si)
                continue
            paint_slots.append(si)
            for im in texs:
                nm = re.sub(r'\.png$', '', im.name, flags=re.IGNORECASE)
                nml = nm.lower()
                if nml.endswith("_n_normal"):
                    if normal_prefix is None:
                        normal_prefix = nm[:-9]
                elif nml.endswith("_n_metal_rough"):
                    if normal_prefix is None:
                        normal_prefix = nm[:-14]
                else:
                    raw_p = nm.split("__")[0]
                    if raw_p.lower().endswith("_c") and albedo_prefix is None:
                        albedo_prefix, albedo_suffix = raw_p[:-2], "c"
                        if im.size[0] > 0 and im.size[1] > 0:
                            tex_size = [int(im.size[0]), int(im.size[1])]
                    elif raw_p.lower().endswith("_a") and albedo_prefix is None:
                        albedo_prefix, albedo_suffix = raw_p[:-2], "a"
                        if im.size[0] > 0 and im.size[1] > 0:
                            tex_size = [int(im.size[0]), int(im.size[1])]

        if not albedo_prefix:
            albedo_prefix = it["mesh"]
        if not normal_prefix:
            normal_prefix = albedo_prefix

        mdir = Path(it["model_dir"])
        raw_c = None
        raw_n_norm = None
        raw_n_mr = None
        for f in sorted(mdir.glob("*.png")):
            fl = f.name.lower()
            if fl.startswith(normal_prefix.lower()) and fl.endswith("_n_normal.png"):
                raw_n_norm = str(f)
            elif fl.startswith(normal_prefix.lower()) and fl.endswith("_n_metal_rough.png"):
                raw_n_mr = str(f)
            elif "_n_" not in fl and fl.startswith(f"{albedo_prefix.lower()}_{albedo_suffix}"):
                raw_c = str(f)

        it["geometry"] = {
            "mesh_name": obj.name,
            "polys": len(obj.data.polygons),
            "main_axis": axis_idx,
            "nose_sign": nose_sign,
            "length_m": round(length, 4),
            "axis_min": round(l_min, 4),
            "axis_max": round(l_max, 4),
            "center_cross": [round(float(c_o0), 4), round(float(c_o1), 4)],
            "r_body_m": round(r_body, 4),
            "r_max_m": round(r_max, 4),
            "bbox_min": [round(float(v), 4) for v in mn],
            "bbox_max": [round(float(v), 4) for v in mx],
        }
        it["texture_slots"] = {
            "paint_slots": paint_slots,
            "glass_slots": glass_slots,
            "albedo_prefix": albedo_prefix,
            "albedo_suffix": albedo_suffix,
            "normal_prefix": normal_prefix,
            "native_size": tex_size,
            "raw_c": raw_c,
            "raw_n_normal": raw_n_norm,
            "raw_n_mr": raw_n_mr,
        }
        out_list.append(it)

    Path(args.profile_out).write_text(json.dumps(out_list, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PROFILED_ORDNANCE_COUNT={len(out_list)}")


def _run_bake_compose_deploy(args):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env
    from wt_skin_toolkit import (
        apply_3d_ao_and_edge,
        build_normal_dds_from_preset,
        extract_aircraft_panel_lines,
        get_pbr_preset,
        load_gray,
        load_rgb,
        merge_skin_blk_entries,
        write_dx9_dds,
    )

    spec_path = Path(args.spec).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    env = resolve_env(game_dir=args.game_dir, work_dir=args.work_dir, blender_exe=args.blender_exe)
    work_dir = Path(env["work_dir"])
    blender_exe = env["blender_exe"]
    if not blender_exe or not os.path.isfile(blender_exe):
        raise SystemExit("ERROR: Blender executable not found.")

    unit_id = spec["unit_id"]
    skin_name = spec.get("skin_name") or f"{unit_id}_custom"
    palette_rgb, pbr_cal = _load_palette(spec)
    pbr_preset_name = spec.get("pbr_preset") or "air_itasha_silk"
    pbr_cfg = pbr_cal if (pbr_cal is not None) else get_pbr_preset(pbr_preset_name)

    out_dir = Path(args.out_dir) if args.out_dir else (work_dir / "ordnance_builds" / skin_name)
    bake_dir = out_dir / "bake"
    final_dir = out_dir / "final_png"
    render_dir = Path(args.render_dir) if args.render_dir else (out_dir / "renders")
    for d in (bake_dir, final_dir, render_dir):
        d.mkdir(parents=True, exist_ok=True)

    enabled_items = [it for it in (spec.get("items") or []) if it.get("enabled", True)]
    if not enabled_items:
        raise SystemExit("ERROR: No enabled items in ordnance_spec.json.")

    # Pre-render cylindrical stencil/artwork strips
    job_items = []
    for idx, it in enumerate(enabled_items):
        mesh = it["mesh"]
        strip_c = bake_dir / f"{idx:02d}_{mesh}_cyl_c.png"
        strip_m = bake_dir / f"{idx:02d}_{mesh}_cyl_m.png"
        has_strip = _render_cylindrical_decal_strip(it, palette_rgb, strip_c, strip_m)
        ji = dict(it)
        ji["index"] = idx
        ji["cyl_strip_c"] = str(strip_c) if has_strip else None
        ji["cyl_strip_m"] = str(strip_m) if has_strip else None
        # Resolve concrete band colors to RGB
        resolved_bands = []
        for b in (it.get("bands") or []):
            resolved_bands.append({
                "t0": float(b["t0"]),
                "t1": float(b["t1"]),
                "rgb": list(_resolve_color_rgb(b.get("color"), palette_rgb, palette_rgb["accent_stripe"])),
            })
        ji["resolved_bands"] = resolved_bands
        job_items.append(ji)

    job_cfg = {
        "unit_id": unit_id,
        "skin_name": skin_name,
        "palette_rgb": palette_rgb,
        "bake_dir": str(bake_dir),
        "final_dir": str(final_dir),
        "render_dir": str(render_dir),
        "res_cap": int(args.res),
        "ao_samples": int(args.ao_samples),
        "items": job_items,
    }
    job_json = out_dir / "_ordnance_bake_job.json"
    job_json.write_text(json.dumps(job_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1. Blender Cycles GPU cylindrical 3D bake + 3D AO for all ordnance
    b_cmd = [
        blender_exe, "-b", "--python", str(Path(__file__).resolve()), "--",
        "--blender-bake",
        "--job-json", str(job_json),
    ]
    print(f"BAKING {len(job_items)} ORDNANCE 3D MODELS ({skin_name})...")
    res = subprocess.run(b_cmd, check=False)
    if res.returncode != 0:
        raise SystemExit(f"ERROR: Blender ordnance bake exited with code {res.returncode}")

    bake_manifest = json.loads((bake_dir / "ordnance_bake_manifest.json").read_text(encoding="utf-8"))

    # 2. Composite native normal panel lines + 3D AO + cylindrical wrap isolation -> final_png/
    composed_list = []
    for entry in bake_manifest["items"]:
        mesh = entry["mesh"]
        w, h = int(entry["size"][0]), int(entry["size"][1])
        ts = entry["texture_slots"]

        base_c = load_rgb(entry["base_c"], (w, h))
        zones = load_rgb(entry["zones_msk"], (w, h))
        ao_3d = load_gray(entry["ao_3d"], (w, h))
        mech_m = load_gray(entry["mech_msk"], (w, h))

        col = base_c.copy()
        art_m = np.zeros((h, w), dtype=np.float32)

        if entry.get("wrap_c") and entry.get("wrap_m") and os.path.isfile(entry["wrap_m"]):
            wc = load_rgb(entry["wrap_c"], (w, h))
            wm = load_gray(entry["wrap_m"], (w, h))
            wm = cv2.GaussianBlur(np.clip(wm * (1.0 - mech_m), 0.0, 1.0), (3, 3), 0)
            col = col * (1.0 - wm[:, :, None]) + wc * wm[:, :, None]
            art_m = wm

        raw_c_path = ts.get("raw_c")
        raw_n_path = ts.get("raw_n_normal")
        raw_mr_path = ts.get("raw_n_mr")

        raw_c_rgb = load_rgb(raw_c_path, (w, h)) if (raw_c_path and os.path.isfile(raw_c_path)) else None
        raw_n_rgb = load_rgb(raw_n_path, (w, h)) if (raw_n_path and os.path.isfile(raw_n_path)) else None

        if raw_c_rgb is not None and raw_n_rgb is not None:
            micro_hi = extract_aircraft_panel_lines(raw_c_rgb, raw_n_rgb, line_strength=0.38, pure_normal=True)
        else:
            micro_hi = np.ones((h, w), dtype=np.float32)

        final_rgb = apply_3d_ao_and_edge(col, ao_3d, micro_hi, art_mask=art_m, preset=pbr_cfg)

        # Preserve native IR glass seeker tip / exhaust metallic inner rim inside mech_m
        if raw_c_rgb is not None:
            mm3 = np.clip(mech_m, 0.0, 1.0)[:, :, None]
            final_rgb = final_rgb * (1.0 - mm3) + raw_c_rgb * mm3

        out_png = final_dir / f"{mesh}_final_c.png"
        Image.fromarray(np.clip(final_rgb * 255.0, 0, 255).astype(np.uint8), "RGB").save(str(out_png))
        print(f"COMPOSED ORDNANCE PNG: {out_png.name} ({w}x{h}, lr_overlap={entry.get('lr_overlap_pct', 0):.1f}%)")

        composed_list.append({
            "mesh": mesh,
            "display_name": entry["display_name"],
            "category": entry["category"],
            "gltf_path": entry["gltf_path"],
            "geometry": entry["geometry"],
            "texture_slots": ts,
            "size": [w, h],
            "preview_png": str(out_png),
            "rgb": final_rgb,
            "accent_msk": zones[:, :, 0],
            "dark_msk": zones[:, :, 1],
            "metal_msk": zones[:, :, 2],
            "art_msk": art_m,
            "mech_msk": mech_m,
        })

    # 3. Optional Multi-Ordnance Studio Showcase Board (--render-preview)
    if args.render_preview:
        render_job = {
            "unit_id": unit_id,
            "skin_name": skin_name,
            "palette_rgb": palette_rgb,
            "pbr_preset": pbr_preset_name,
            "render_dir": str(render_dir),
            "samples": int(args.render_samples),
            "items": [
                {
                    "mesh": c["mesh"],
                    "display_name": c["display_name"],
                    "category": c["category"],
                    "gltf_path": c["gltf_path"],
                    "geometry": c["geometry"],
                    "texture_slots": c["texture_slots"],
                    "preview_png": c["preview_png"],
                }
                for c in composed_list
            ],
        }
        rj_path = out_dir / "_ordnance_render_job.json"
        rj_path.write_text(json.dumps(render_job, ensure_ascii=False, indent=2), encoding="utf-8")

        r_cmd = [
            blender_exe, "-b", "--python", str(Path(__file__).resolve()), "--",
            "--blender-showcase",
            "--job-json", str(rj_path),
        ]
        print(f"RENDERING MULTI-ORDNANCE SHOWCASE BOARD -> {render_dir}")
        res = subprocess.run(r_cmd, check=False)
        if res.returncode != 0:
            raise SystemExit(f"ERROR: Blender showcase render exited with code {res.returncode}")
        print(f"SHOWCASE_READY: {render_dir / f'{skin_name}_ordnance_showcase.png'}")

    if not args.deploy:
        print("ORDNANCE_PREVIEW_ONLY_COMPLETE (UserSkins untouched). Pass --deploy --skin-dir <dir> after confirming preview.")
        return

    # 4. Confirmed DX9 Deployment & Safe Incremental Merge into <unit_id>.blk
    if args.skin_dir:
        skin_dir = Path(args.skin_dir)
    elif env.get("userskins_dir"):
        skin_dir = Path(env["userskins_dir"]) / skin_name
    else:
        raise SystemExit("ERROR: Provide --skin-dir or ensure War Thunder UserSkins is discoverable.")
    skin_dir.mkdir(parents=True, exist_ok=True)

    replace_pairs = []
    written_c = set()
    written_n = set()

    for c in composed_list:
        ts = c["texture_slots"]
        apref = ts["albedo_prefix"]
        asuf = ts.get("albedo_suffix", "c")
        npref = ts["normal_prefix"]
        w, h = c["size"]

        c_fname = f"{apref}_{asuf}.dds"
        n_fname = f"{npref}_n.dds"

        if c_fname not in written_c:
            write_dx9_dds(c["rgb"], str(skin_dir / c_fname), vehicle_type="air")
            written_c.add(c_fname)
            replace_pairs.append((f"{apref}_{asuf}*", c_fname))

        if n_fname not in written_n and ts.get("raw_n_normal") and ts.get("raw_n_mr"):
            build_normal_dds_from_preset(
                ts["raw_n_normal"], ts["raw_n_mr"], str(skin_dir / n_fname), (w, h),
                preset=pbr_cfg,
                accent_mask=c["accent_msk"],
                dark_mask=c["dark_msk"],
                art_mask=c["art_msk"],
                metal_mask=c["metal_msk"],
                mech_preserve_mask=c["mech_msk"],
            )
            written_n.add(n_fname)
            replace_pairs.append((f"{npref}_n*", n_fname))

    blk_path = skin_dir / f"{unit_id}.blk"
    merge_skin_blk_entries(str(blk_path), replace_pairs)

    # Hygiene guard: verify zero PNGs inside deployed skin_dir
    for sp in skin_dir.glob("*.png"):
        sp.unlink()
    print(f"ORDNANCE_DEPLOY_COMPLETE: {skin_dir} (added/updated {len(replace_pairs)} BLK slots; press Alt+F9 in hangar)")


def _run_blender_bake(args):
    import bpy
    import bmesh
    from mathutils import Vector

    job = json.loads(Path(args.job_json).read_text(encoding="utf-8-sig"))
    palette_rgb = job["palette_rgb"]
    bake_dir = Path(job["bake_dir"])
    res_cap = int(job["res_cap"])
    ao_samples = int(job["ao_samples"])

    c_pri = _rgb_to_srgb_linear(palette_rgb["primary_base"])
    c_sec = _rgb_to_srgb_linear(palette_rgb["secondary_panel"])
    c_drk = _rgb_to_srgb_linear(palette_rgb["dark_frame"])
    c_acc = _rgb_to_srgb_linear(palette_rgb["accent_stripe"])
    c_trm = _rgb_to_srgb_linear(palette_rgb["trim_highlight"])
    c_noz = (0.14, 0.15, 0.17, 1.0)

    def _setup_cycles(scene):
        scene.render.engine = 'CYCLES'
        gpu = 'CPU'
        try:
            prefs = bpy.context.preferences.addons['cycles'].preferences
            prefs.refresh_devices()
            for backend in ('OPTIX', 'CUDA', 'HIP', 'METAL'):
                try:
                    prefs.compute_device_type = backend
                    prefs.get_devices()
                    if any(d.type == backend for d in prefs.devices):
                        for d in prefs.devices:
                            d.use = (d.type == backend)
                        scene.cycles.device = 'GPU'
                        gpu = backend
                        break
                except Exception:
                    pass
        except Exception:
            scene.cycles.device = 'CPU'
        scene.view_settings.view_transform = 'Standard'
        scene.render.bake.use_pass_direct = False
        scene.render.bake.use_pass_indirect = False
        scene.render.bake.use_pass_color = True
        return gpu

    def _math(nt, op, a, b=None, clamp=False):
        n = nt.nodes.new('ShaderNodeMath')
        n.operation = op
        n.use_clamp = clamp
        if isinstance(a, (int, float)):
            n.inputs[0].default_value = float(a)
        else:
            nt.links.new(a, n.inputs[0])
        if b is not None:
            if isinstance(b, (int, float)):
                n.inputs[1].default_value = float(b)
            else:
                nt.links.new(b, n.inputs[1])
        return n.outputs['Value']

    def _map_range(nt, val, fmin, fmax, tmin=0.0, tmax=1.0, clamp=True, interp='LINEAR'):
        n = nt.nodes.new('ShaderNodeMapRange')
        n.clamp = clamp
        n.interpolation_type = interp
        n.inputs['From Min'].default_value = float(fmin)
        n.inputs['From Max'].default_value = float(fmax)
        n.inputs['To Min'].default_value = float(tmin)
        n.inputs['To Max'].default_value = float(tmax)
        nt.links.new(val, n.inputs['Value'])
        return n.outputs['Result']

    def _mix_col(nt, fac, ca, cb):
        n = nt.nodes.new('ShaderNodeMix')
        n.data_type = 'RGBA'
        n.clamp_factor = True
        if isinstance(fac, (int, float)):
            n.inputs['Factor'].default_value = float(fac)
        else:
            nt.links.new(fac, n.inputs['Factor'])
        if isinstance(ca, tuple):
            n.inputs['A'].default_value = ca
        else:
            nt.links.new(ca, n.inputs['A'])
        if isinstance(cb, tuple):
            n.inputs['B'].default_value = cb
        else:
            nt.links.new(cb, n.inputs['B'])
        return n.outputs['Result']

    manifest_items = []
    gpu_backend = 'CPU'

    for it in job["items"]:
        mesh = it["mesh"]
        geo_i = it["geometry"]
        ts = it["texture_slots"]
        paint_set = set(ts.get("paint_slots") or [0])

        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=it["gltf_path"])
        scene = bpy.context.scene
        gpu_backend = _setup_cycles(scene)

        obj = bpy.data.objects.get(geo_i["mesh_name"]) or max(
            [o for o in bpy.data.objects if o.type == 'MESH'], key=lambda o: len(o.data.polygons)
        )
        obj.hide_render = True
        mw = obj.matrix_world
        m3 = mw.to_3x3()

        # Resolution matches native aspect ratio capped at res_cap (e.g. 2048x2048 or 2048x1024)
        nw0, nh0 = ts.get("native_size") or [1024, 1024]
        if nw0 >= nh0 * 1.6:
            w, h = res_cap, res_cap // 2
        elif nh0 >= nw0 * 1.6:
            w, h = res_cap // 2, res_cap
        else:
            w, h = res_cap, res_cap

        axis_idx = int(geo_i["main_axis"])
        other = [i for i in range(3) if i != axis_idx]
        nose_sign = int(geo_i["nose_sign"])
        l_min, l_max = float(geo_i["axis_min"]), float(geo_i["axis_max"])
        c_o0, c_o1 = float(geo_i["center_cross"][0]), float(geo_i["center_cross"][1])
        r_body = max(0.02, float(geo_i["r_body_m"]))
        r_max = max(r_body + 0.01, float(geo_i["r_max_m"]))
        has_fins = (r_max > r_body * 1.25)

        style_key = it.get("style") or "itasha_theme"
        st_cfg = ORDNANCE_STYLES.get(style_key, ORDNANCE_STYLES["itasha_theme"])
        nose_mode = str(it.get("nose_mode") or "radome_dark")
        fin_mode = str(it.get("fin_mode") or st_cfg["fin_mode"])
        body_split = st_cfg["body_split"]
        bands = it.get("resolved_bands") or []

        def create_sub(name, pred=None):
            dm = obj.data.copy()
            do = bpy.data.objects.new(name, dm)
            do.matrix_world = obj.matrix_world.copy()
            bpy.context.collection.objects.link(do)
            bm = bmesh.new()
            bm.from_mesh(dm)
            to_del = []
            for f in bm.faces:
                if f.material_index not in paint_set:
                    to_del.append(f)
                    continue
                if pred is not None:
                    cw = mw @ f.calc_center_median()
                    nw = (m3 @ f.normal).normalized()
                    if not pred(cw, nw):
                        to_del.append(f)
            bmesh.ops.delete(bm, geom=to_del, context='FACES')
            bm.to_mesh(dm)
            bm.free()
            return do

        def bake_one(do, builder, bw, bh, out_png, samples=1, margin=8, is_noncolor=False):
            if len(do.data.polygons) == 0:
                bpy.data.objects.remove(do, do_unlink=True)
                return False
            scene.cycles.samples = samples
            scene.cycles.use_denoising = False
            scene.render.bake.margin = margin
            mat = bpy.data.materials.new(do.name + "_m")
            mat.use_nodes = True
            nt = mat.node_tree
            nt.nodes.clear()
            out = nt.nodes.new('ShaderNodeOutputMaterial')
            em = nt.nodes.new('ShaderNodeEmission')
            nt.links.new(em.outputs['Emission'], out.inputs['Surface'])
            nt.links.new(builder(nt), em.inputs['Color'])

            img = bpy.data.images.new(do.name + "_i", width=bw, height=bh, alpha=False)
            img.colorspace_settings.name = 'Non-Color' if is_noncolor else 'sRGB'
            tex = nt.nodes.new('ShaderNodeTexImage')
            tex.image = img
            nt.nodes.active = tex

            do.data.materials.clear()
            do.data.materials.append(mat)
            for p in do.data.polygons:
                p.material_index = 0

            bpy.ops.object.select_all(action='DESELECT')
            do.select_set(True)
            bpy.context.view_layer.objects.active = do
            bpy.ops.object.bake(type='EMIT')

            img.filepath_raw = str(out_png)
            img.file_format = 'PNG'
            img.save()
            bpy.data.objects.remove(do, do_unlink=True)
            bpy.data.images.remove(img)
            return True

        axis_names = ('X', 'Y', 'Z')

        def _cyl_coords(nt):
            geo = nt.nodes.new('ShaderNodeNewGeometry')
            sep = nt.nodes.new('ShaderNodeSeparateXYZ')
            nt.links.new(geo.outputs['Position'], sep.inputs['Vector'])
            a_out = sep.outputs[axis_names[axis_idx]]
            o0_out = _math(nt, 'SUBTRACT', sep.outputs[axis_names[other[0]]], c_o0)
            o1_out = _math(nt, 'SUBTRACT', sep.outputs[axis_names[other[1]]], c_o1)

            t_val = _map_range(nt, a_out, l_min, l_max, 0.0, 1.0) if nose_sign > 0 else _map_range(nt, a_out, l_max, l_min, 0.0, 1.0)
            r_val = _math(nt, 'SQRT', _math(nt, 'ADD', _math(nt, 'MULTIPLY', o0_out, o0_out), _math(nt, 'MULTIPLY', o1_out, o1_out)))
            ang = _math(nt, 'ARCTAN2', o0_out, o1_out)  # [-pi..+pi], positive on +Y (left)
            ang_norm = _map_range(nt, ang, -math.pi, math.pi, 0.0, 1.0)
            return t_val, r_val, ang_norm, o0_out, o1_out

        def _build_ordnance_shader(nt, mode="color"):
            t_val, r_val, ang_norm, o0_out, o1_out = _cyl_coords(nt)

            if has_fins:
                m_fin = _map_range(nt, r_val, r_body * 1.12, r_body * 1.22, 0.0, 1.0)
                r_tip0 = r_body + (r_max - r_body) * 0.66
                r_tip1 = r_body + (r_max - r_body) * 0.78
                m_tip = _math(nt, 'MULTIPLY', m_fin, _map_range(nt, r_val, r_tip0, r_tip1, 0.0, 1.0))
            else:
                m_fin = _map_range(nt, r_val, r_max * 2.0, r_max * 2.1, 0.0, 0.0)
                m_tip = m_fin

            not_fin = _math(nt, 'SUBTRACT', 1.0, m_fin, clamp=True)
            nose_cut = 0.85 if it["category"] in ("missile_radar", "missile_ir", "missile_agm") else 0.87
            m_nose = _math(nt, 'MULTIPLY', _map_range(nt, t_val, nose_cut - 0.008, nose_cut + 0.008, 0.0, 1.0), not_fin)
            m_collar = _math(nt, 'MULTIPLY',
                             _math(nt, 'MULTIPLY',
                                   _map_range(nt, t_val, nose_cut - 0.022, nose_cut - 0.015, 0.0, 1.0),
                                   _map_range(nt, t_val, nose_cut - 0.004, nose_cut + 0.003, 1.0, 0.0)),
                             not_fin)
            m_noz = _math(nt, 'MULTIPLY', _map_range(nt, t_val, 0.055, 0.085, 1.0, 0.0), not_fin)

            # Mechanical/optical preserve mask (IR glass seeker tip + rocket exhaust)
            if nose_mode == "ir_glass":
                m_ir_tip = _math(nt, 'MULTIPLY', _map_range(nt, t_val, 0.90, 0.92, 0.0, 1.0), not_fin)
                m_mech = _math(nt, 'MAXIMUM', m_ir_tip, m_noz)
            elif nose_mode == "pod_lens":
                m_lens = _math(nt, 'MULTIPLY', _map_range(nt, t_val, 0.88, 0.91, 0.0, 1.0), not_fin)
                m_mech = _math(nt, 'MAXIMUM', m_lens, m_noz)
            else:
                m_mech = m_noz

            if mode == "mech":
                cb = nt.nodes.new('ShaderNodeCombineColor')
                nt.links.new(m_mech, cb.inputs['Red'])
                nt.links.new(m_mech, cb.inputs['Green'])
                nt.links.new(m_mech, cb.inputs['Blue'])
                return cb.outputs['Color']

            # Body split pattern
            if body_split == "stealth_dark":
                col = c_drk
                m_dark = _map_range(nt, t_val, 0.0, 0.01, 1.0, 1.0)
            elif body_split == "longitudinal_stripe":
                abs_o1 = _math(nt, 'ABSOLUTE', o1_out)
                m_stripe = _math(nt, 'MULTIPLY', _map_range(nt, abs_o1, r_body * 0.22, r_body * 0.28, 1.0, 0.0), not_fin)
                col = _mix_col(nt, m_stripe, c_pri, c_sec)
                m_dark = _map_range(nt, t_val, 0.08, 0.22, 1.0, 0.0)
                col = _mix_col(nt, _math(nt, 'MULTIPLY', m_dark, not_fin), col, c_drk)
            elif body_split == "solid_clean":
                col = c_pri
                m_dark = _map_range(nt, t_val, 0.0, 0.01, 0.0, 0.0)
            else:  # dual_clean
                m_rear_sec = _math(nt, 'MULTIPLY', _map_range(nt, t_val, 0.24, 0.26, 1.0, 0.0), not_fin)
                col = _mix_col(nt, m_rear_sec, c_pri, c_sec)
                m_dark = _map_range(nt, t_val, 0.0, 0.01, 0.0, 0.0)

            # Axial color bands
            m_acc_all = m_tip
            for b in bands:
                bt0, bt1 = b["t0"], b["t1"]
                mb = _math(nt, 'MULTIPLY',
                           _math(nt, 'MULTIPLY',
                                 _map_range(nt, t_val, bt0 - 0.004, bt0 + 0.002, 0.0, 1.0),
                                 _map_range(nt, t_val, bt1 - 0.002, bt1 + 0.004, 1.0, 0.0)),
                           not_fin)
                col = _mix_col(nt, mb, col, _rgb_to_srgb_linear(b["rgb"]))
                m_acc_all = _math(nt, 'MAXIMUM', m_acc_all, mb)

            # Nose radome / seeker housing & metallic collar
            if nose_mode == "radome_dark":
                col = _mix_col(nt, m_nose, col, c_drk)
                m_dark = _math(nt, 'MAXIMUM', m_dark, m_nose)
            elif nose_mode == "tank_nose_accent":
                col = _mix_col(nt, m_nose, col, c_sec)
            elif nose_mode == "ir_glass":
                col = _mix_col(nt, m_nose, col, c_drk)
                m_dark = _math(nt, 'MAXIMUM', m_dark, m_nose)
            col = _mix_col(nt, m_collar, col, c_trm)

            # Fins coloring
            if has_fins:
                if fin_mode == "solid_dark":
                    col = _mix_col(nt, m_fin, col, c_drk)
                    m_dark = _math(nt, 'MAXIMUM', m_dark, m_fin)
                elif fin_mode == "dark_tip_accent":
                    col = _mix_col(nt, m_fin, col, c_drk)
                    col = _mix_col(nt, m_tip, col, c_acc)
                    m_dark = _math(nt, 'MAXIMUM', m_dark, _math(nt, 'MULTIPLY', m_fin, _math(nt, 'SUBTRACT', 1.0, m_tip, clamp=True)))
                else:  # two_tone_tip
                    col = _mix_col(nt, m_fin, col, c_sec)
                    col = _mix_col(nt, m_tip, col, c_acc)

            # Tail nozzle metal
            col = _mix_col(nt, m_noz, col, c_noz)
            m_met = _math(nt, 'MAXIMUM', m_noz, m_collar)

            if mode == "zones":
                cb = nt.nodes.new('ShaderNodeCombineColor')
                nt.links.new(m_acc_all, cb.inputs['Red'])
                nt.links.new(m_dark, cb.inputs['Green'])
                nt.links.new(m_met, cb.inputs['Blue'])
                return cb.outputs['Color']

            return col

        p_base = bake_dir / f"{mesh}_base_c.png"
        p_zones = bake_dir / f"{mesh}_zones_msk.png"
        p_mech = bake_dir / f"{mesh}_mech_msk.png"
        p_ao = bake_dir / f"{mesh}_ao.png"

        bake_one(create_sub("o_base"), lambda nt: _build_ordnance_shader(nt, "color"), w, h, p_base, samples=1, margin=8, is_noncolor=False)
        bake_one(create_sub("o_zone"), lambda nt: _build_ordnance_shader(nt, "zones"), w, h, p_zones, samples=1, margin=6, is_noncolor=True)
        bake_one(create_sub("o_mech"), lambda nt: _build_ordnance_shader(nt, "mech"),  w, h, p_mech,  samples=1, margin=6, is_noncolor=True)

        def _ao_b(nt):
            ao = nt.nodes.new('ShaderNodeAmbientOcclusion')
            ao.samples = 16
            ao.inputs['Distance'].default_value = 0.25
            return ao.outputs['Color']

        bake_one(create_sub("o_ao"), _ao_b, w, h, p_ao, samples=ao_samples, margin=8, is_noncolor=True)

        # Measure L/R UV mirror overlap on missile body
        p_lf = bake_dir / f"{mesh}_lfull.png"
        p_rf = bake_dir / f"{mesh}_rfull.png"
        def _white_b(nt):
            rgb = nt.nodes.new('ShaderNodeRGB')
            rgb.outputs['Color'].default_value = (1.0, 1.0, 1.0, 1.0)
            return rgb.outputs['Color']
        ok_l = bake_one(create_sub("o_lf", lambda cw, nw: (cw[other[0]] - c_o0) > 0.004), _white_b, 512, 512, p_lf, margin=2, is_noncolor=True)
        ok_r = bake_one(create_sub("o_rf", lambda cw, nw: (cw[other[0]] - c_o0) < -0.004), _white_b, 512, 512, p_rf, margin=2, is_noncolor=True)
        lr_pct = 0.0
        if ok_l and ok_r:
            la = np.array(Image.open(p_lf).convert('L')) > 127
            ra = np.array(Image.open(p_rf).convert('L')) > 127
            lr_pct = round(100.0 * int((la & ra).sum()) / max(1, min(int(la.sum()), int(ra.sum()))), 2)

        # Cylindrical wrap decal & stencil baking (only on cylindrical tube, strictly gated away from fins!)
        p_wc = p_wm = None
        if it.get("cyl_strip_c") and it.get("cyl_strip_m"):
            img_wc = bpy.data.images.load(it["cyl_strip_c"])
            img_wc.colorspace_settings.name = 'sRGB'
            img_wm = bpy.data.images.load(it["cyl_strip_m"])
            img_wm.colorspace_settings.name = 'Non-Color'

            def _wrap_shader(nt, mode="color"):
                t_val, r_val, ang_norm, _, _ = _cyl_coords(nt)
                comb = nt.nodes.new('ShaderNodeCombineXYZ')
                nt.links.new(t_val, comb.inputs['X'])
                nt.links.new(ang_norm, comb.inputs['Y'])
                comb.inputs['Z'].default_value = 0.0

                tex = nt.nodes.new('ShaderNodeTexImage')
                tex.extension = 'CLIP'
                tex.interpolation = 'Cubic'
                tex.image = img_wc if mode == "color" else img_wm
                nt.links.new(comb.outputs['Vector'], tex.inputs['Vector'])

                if mode == "color":
                    return tex.outputs['Color']

                # Gate strictly to cylindrical tube (exclude fins & nose/nozzle)
                not_fin = _map_range(nt, r_val, r_body * 1.08, r_body * 1.18, 1.0, 0.0) if has_fins else 1.0
                m_out = _math(nt, 'MULTIPLY', tex.outputs['Color'], not_fin) if not isinstance(not_fin, float) else tex.outputs['Color']
                cb = nt.nodes.new('ShaderNodeCombineColor')
                nt.links.new(m_out, cb.inputs['Red'])
                nt.links.new(m_out, cb.inputs['Green'])
                nt.links.new(m_out, cb.inputs['Blue'])
                return cb.outputs['Color']

            p_wc = bake_dir / f"{mesh}_wrap_c.png"
            p_wm = bake_dir / f"{mesh}_wrap_m.png"
            # If L/R share mirrored UV (>40%), bake wrap cleanly from the -Y right side only so left & right don't overwrite each other
            wrap_pred = (lambda cw, nw: (cw[other[0]] - c_o0) <= 0.002) if lr_pct > 40.0 else None
            bake_one(create_sub("o_wc", wrap_pred), lambda nt: _wrap_shader(nt, "color"), w, h, p_wc, samples=1, margin=4, is_noncolor=False)
            bake_one(create_sub("o_wm", wrap_pred), lambda nt: _wrap_shader(nt, "mask"),  w, h, p_wm, samples=1, margin=4, is_noncolor=True)
            bpy.data.images.remove(img_wc)
            bpy.data.images.remove(img_wm)

        manifest_items.append({
            "mesh": mesh,
            "display_name": it["display_name"],
            "category": it["category"],
            "gltf_path": it["gltf_path"],
            "geometry": geo_i,
            "texture_slots": ts,
            "size": [w, h],
            "base_c": str(p_base),
            "zones_msk": str(p_zones),
            "mech_msk": str(p_mech),
            "ao_3d": str(p_ao),
            "wrap_c": str(p_wc) if p_wc else None,
            "wrap_m": str(p_wm) if p_wm else None,
            "rfull_msk": str(p_rf) if ok_r else None,
            "lr_overlap_pct": lr_pct,
        })

    m_path = bake_dir / "ordnance_bake_manifest.json"
    m_path.write_text(json.dumps({"gpu": gpu_backend, "items": manifest_items}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"ORDNANCE_BAKE_DONE: {m_path} (items={len(manifest_items)}, gpu={gpu_backend})")


def _run_blender_showcase(args):
    """Renders a crisp multi-ordnance studio showcase board (Side Profile + Front-3/4 Hero per item)."""
    import bpy
    from mathutils import Vector

    job = json.loads(Path(args.job_json).read_text(encoding="utf-8-sig"))
    render_dir = Path(job["render_dir"])
    render_dir.mkdir(parents=True, exist_ok=True)
    samples = int(job.get("samples", 32))
    items = job["items"]

    tile_w, tile_h = 1100, 360
    hero_w, hero_h = 560, 360
    pad = 24
    header_h = 74
    row_h = tile_h + 44
    board_w = pad * 3 + tile_w + hero_w
    board_h = header_h + pad + len(items) * (row_h + pad)

    board = Image.new("RGB", (board_w, board_h), (14, 19, 30))
    dr = ImageDraw.Draw(board)

    # Header banner with palette swatches
    dr.rectangle([0, 0, board_w, header_h], fill=(20, 28, 44))
    f_title = _load_font(26)
    f_sub = _load_font(16)
    f_lbl = _load_font(18)
    dr.text((pad, 14), f"{job['skin_name']}  ·  3D Custom Ordnance Showcase ({len(items)} items)", font=f_title, fill=(238, 245, 255))
    dr.text((pad, 46), f"Unit: {job['unit_id']}   |   PBR: {job['pbr_preset']}   |   Native Normal Rivets Preserved   |   Preview Only (Not Yet Deployed)", font=f_sub, fill=(148, 174, 206))

    sw_x = board_w - pad - 5 * 34
    for role in ("primary_base", "secondary_panel", "dark_frame", "accent_stripe", "trim_highlight"):
        col = tuple(job["palette_rgb"].get(role, (180, 180, 180)))
        dr.rectangle([sw_x, 20, sw_x + 26, 46], fill=col, outline=(220, 230, 245), width=1)
        sw_x += 34

    for idx, it in enumerate(items):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=it["gltf_path"])
        scene = bpy.context.scene
        scene.render.engine = 'CYCLES'
        try:
            prefs = bpy.context.preferences.addons['cycles'].preferences
            prefs.refresh_devices()
            for backend in ('OPTIX', 'CUDA', 'HIP', 'METAL'):
                try:
                    prefs.compute_device_type = backend
                    prefs.get_devices()
                    if any(d.type == backend for d in prefs.devices):
                        for d in prefs.devices:
                            d.use = (d.type == backend)
                        scene.cycles.device = 'GPU'
                        break
                except Exception:
                    pass
        except Exception:
            scene.cycles.device = 'CPU'

        scene.cycles.samples = samples
        scene.cycles.use_denoising = True
        scene.view_settings.view_transform = 'AgX'

        world = bpy.data.worlds.new("W")
        scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs[0].default_value = (0.09, 0.12, 0.18, 1.0)
            bg.inputs[1].default_value = 1.15

        obj = bpy.data.objects.get(it["geometry"]["mesh_name"]) or max(
            [o for o in bpy.data.objects if o.type == 'MESH'], key=lambda o: len(o.data.polygons)
        )
        img_new = bpy.data.images.load(it["preview_png"])
        paint_set = set(it["texture_slots"].get("paint_slots") or [0])

        for si, slot in enumerate(obj.material_slots):
            if si not in paint_set:
                continue
            m = slot.material
            if not m or not m.use_nodes:
                continue
            nt = m.node_tree
            for n in nt.nodes:
                if n.type == 'TEX_IMAGE' and n.image and "_n_" not in n.image.name.lower():
                    n.image = img_new
                elif n.type == 'BSDF_PRINCIPLED':
                    for inp in ('Roughness', 'Metallic'):
                        if inp in n.inputs and n.inputs[inp].is_linked:
                            for lk in list(n.inputs[inp].links):
                                nt.links.remove(lk)
                    n.inputs['Metallic'].default_value = 0.20
                    n.inputs['Roughness'].default_value = 0.24
                    if 'Coat Weight' in n.inputs:
                        n.inputs['Coat Weight'].default_value = 0.55
                    if 'Coat Roughness' in n.inputs:
                        n.inputs['Coat Roughness'].default_value = 0.08

        g = it["geometry"]
        bmin, bmax = Vector(g["bbox_min"]), Vector(g["bbox_max"])
        ctr = (bmin + bmax) * 0.5
        L = max(0.5, float(g["length_m"]))
        ax = int(g["main_axis"])
        nsign = int(g["nose_sign"])
        # Build unit vectors: fwd (nose), side (+Y or perpendicular), up (+Z)
        fwd = Vector((nsign if ax == 0 else 0, nsign if ax == 1 else 0, nsign if ax == 2 else 0))
        up = Vector((0, 0, 1)) if ax != 2 else Vector((1, 0, 0))
        side = up.cross(fwd).normalized()  # viewer left (+Y when fwd=+X)

        cam_d = bpy.data.cameras.new("C")
        cam_o = bpy.data.objects.new("C", cam_d)
        bpy.context.collection.objects.link(cam_o)
        scene.camera = cam_o

        # Balanced studio area lights (no highlight blowout, preserves true paint saturation & specular form)
        for lname, en, off in (
            ("K", 105 * L * L, fwd * (L * 0.45) - side * (L * 1.15) + up * (L * 0.78)),
            ("R",  70 * L * L, -fwd * (L * 0.55) + side * (L * 0.85) + up * (L * 0.55)),
            ("B",  42 * L * L, -side * (L * 0.65) - up * (L * 0.90)),
        ):
            ld = bpy.data.lights.new(lname, type='AREA')
            ld.energy = en
            ld.size = L * 0.95
            lo = bpy.data.objects.new(lname, ld)
            bpy.context.collection.objects.link(lo)
            lo.location = ctr + off
            lo.rotation_euler = (ctr - lo.location).to_track_quat('-Z', 'Y').to_euler()

        def aim(pos, tgt, lens=50):
            cam_d.lens = lens
            cam_o.location = pos
            cam_o.rotation_euler = (tgt - pos).to_track_quat('-Z', 'Y').to_euler()

        # View 1: Full-Length Side Profile (100% uncropped nose-to-nozzle with clean breathing room)
        scene.render.resolution_x = tile_w
        scene.render.resolution_y = tile_h
        aim(ctr - side * (L * 1.52) + up * (L * 0.03), ctr, lens=50)
        p_side = render_dir / f"{it['mesh']}_side.png"
        scene.render.filepath = str(p_side)
        bpy.ops.render.render(write_still=True)

        # View 2: Dramatic Front-3/4 Hero Angle (nose cone & cruciform fins framed cleanly)
        scene.render.resolution_x = hero_w
        scene.render.resolution_y = hero_h
        aim(ctr + fwd * (L * 0.82) - side * (L * 0.76) + up * (L * 0.30), ctr + fwd * (L * 0.04), lens=46)
        p_hero = render_dir / f"{it['mesh']}_hero.png"
        scene.render.filepath = str(p_hero)
        bpy.ops.render.render(write_still=True)

        # Paste onto showcase board
        ry = header_h + pad + idx * (row_h + pad)
        ts = it["texture_slots"]
        dr.rectangle([pad, ry, board_w - pad, ry + 36], fill=(24, 34, 52))
        lbl = f"#{idx + 1}  {it['display_name']}  [{it['category']}]   |   L={L:.2f}m   |   BLK: {ts['albedo_prefix']}_{ts['albedo_suffix']}*  +  {ts['normal_prefix']}_n*"
        dr.text((pad + 14, ry + 8), lbl, font=f_lbl, fill=(230, 242, 255))

        board.paste(Image.open(p_side).convert("RGB"), (pad, ry + 40))
        board.paste(Image.open(p_hero).convert("RGB"), (pad * 2 + tile_w, ry + 40))

    board_path = render_dir / f"{job['skin_name']}_ordnance_showcase.png"
    board.save(str(board_path))
    print(f"SHOWCASE_BOARD_SAVED: {board_path}")


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else argv[1:]

    ap = argparse.ArgumentParser(description="Declarative 3D War Thunder aircraft ordnance (missiles/tanks/pods/bombs) skin engine.")
    ap.add_argument("--blender-profile", action="store_true")
    ap.add_argument("--blender-bake", action="store_true")
    ap.add_argument("--blender-showcase", action="store_true")
    ap.add_argument("--profile-in", default=None)
    ap.add_argument("--profile-out", default=None)
    ap.add_argument("--job-json", default=None)

    ap.add_argument("--init-spec", action="store_true", help="Discover aircraft ordnance, unpack 3D models & emit ordnance_spec.json")
    ap.add_argument("--unit", default=None, help="War Thunder aircraft unit ID (e.g. mirage_2000_5ei, f_15j_kai)")
    ap.add_argument("--blueprint", default=None, help="Optional aircraft design_blueprint.json for 5-color palette sync")
    ap.add_argument("--skin-name", default=None, help="Target skin folder name")
    ap.add_argument("--style", default="itasha_theme", choices=list(ORDNANCE_STYLES.keys()))
    ap.add_argument("--pbr-preset", default=None)
    ap.add_argument("--stencil-prefix", default=None, help="Optional prefix for missile stencil text (e.g. 'SIGRIKA')")
    ap.add_argument("--wrap-image", default=None, help="Optional character/emblem artwork path for cylindrical wrap decals")
    ap.add_argument("--filter", default=None, help="Optional comma-separated filter keywords (e.g. 'mica,magic,drop_tank')")
    ap.add_argument("--missiles-only", action="store_true", help="Discover missiles only (skip drop tanks & bombs)")
    ap.add_argument("--force-unpack", action="store_true")
    ap.add_argument("--out", default="ordnance_spec.json", help="Output path for --init-spec")

    ap.add_argument("--spec", default=None, help="Path to ordnance_spec.json")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--render-dir", default=None)
    ap.add_argument("--render-preview", action="store_true", help="Render multi-ordnance studio showcase board")
    ap.add_argument("--render-samples", type=int, default=32)
    ap.add_argument("--res", type=int, default=2048, help="Max ordnance texture width (default 2048)")
    ap.add_argument("--ao-samples", type=int, default=16)
    ap.add_argument("--deploy", action="store_true", help="Export DX9 .dds and merge replace_tex entries into aircraft UserSkins .blk")
    ap.add_argument("--skin-dir", default=None, help="Target aircraft UserSkins/<skin_name> directory for --deploy")
    ap.add_argument("--game-dir", default=None)
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--blender-exe", default=None)
    ap.add_argument("--wt-unpack-exe", default=None)
    args = ap.parse_args(argv)

    if args.blender_profile:
        _run_blender_profile(args)
    elif args.blender_bake:
        _run_blender_bake(args)
    elif args.blender_showcase:
        _run_blender_showcase(args)
    elif args.init_spec:
        if not args.unit:
            raise SystemExit("ERROR: --init-spec requires --unit <aircraft_unit_id>")
        _cmd_init_spec(args)
    else:
        if not args.spec:
            raise SystemExit("ERROR: Provide --spec <ordnance_spec.json> or --init-spec")
        _run_bake_compose_deploy(args)


if __name__ == "__main__":
    main()
