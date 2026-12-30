"""
Declarative 3D Precision Skin Baking Engine (bake_wt_skin.py).

Eliminates error-prone hand-coded Blender ShaderNode scripts by reading a simple
declarative `skin_spec.json` alongside `vehicle_profile.json` and `design_blueprint.json`.

Key safeguards enforced automatically (friendly to all LLMs including text-only models):
  - 100% pixel-exact ShaderNodeNewGeometry.Position/Normal baking (zero vertex-color jaggies)
  - Hard-coded `extension='CLIP'` & strict normal gating on every decal (zero UV stretch/bleed)
  - Exact right-handed tangent-plane projection (T_u x T_v = N_proj) synced with prep_wt_vehicle.py
  - Native aspect-ratio preservation for soft_rect/portrait decals (zero character stretching)
  - Mathematically exact 1:1 circular medallions centered in safe_circle (zero hatch/box notches)
  - Automatic 3D radial cylindrical wheel/hub/chrome-lip baking from detected_wheels
  - Multi-slot support for body, turret, gun, and modern MBT addon armor packages

Usage:
  1. Generate starter spec with detected safe zones:
     python bake_wt_skin.py --init-spec --profile vehicle_profile.json --blueprint design_blueprint.json --out skin_spec.json
  2. Run Cycles GPU 3D baking:
     python bake_wt_skin.py --spec skin_spec.json [--out-dir <bake_out_dir>] [--res 4096]
"""

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


_MIRROR_ZONE_PAIRS = {
    "left_side": "right_side",
    "right_side": "left_side",
    "turret_left": "turret_right",
    "turret_right": "turret_left",
    "tail_left": "tail_right",
    "tail_right": "tail_left",
    "fuselage_left": "fuselage_right",
    "fuselage_right": "fuselage_left",
    "top_wing_left": "top_wing_right",
    "top_wing_right": "top_wing_left",
}


def _expand_mirror_pair_decals(raw_decals):
    """
    Expand decals with `mirror_pair: true` into two independent left/right decals using exact
    right-handed tangent-plane symmetry (u -> -u, v -> v).
    Smart flip_x default:
      - `text` and `stencil_box` marks keep `mirror_flip_x=False` (forward readable on both flanks!)
      - artwork / directional marks default to `mirror_flip_x=True` (face nose symmetrically on both flanks)
    Explicit `mirror_flip_x` in the decal overrides the default.
    """
    out = []
    for idx, dec in enumerate(raw_decals or []):
        base = dict(dec)
        out.append(base)
        if not base.get("mirror_pair", False):
            continue
        z_low = str(base.get("zone") or "").lower()
        opp_zone = _MIRROR_ZONE_PAIRS.get(z_low)
        if not opp_zone:
            continue

        mir = dict(base)
        mir["mirror_pair"] = False
        mir["_mirrored_from"] = str(base.get("id") or f"decal_{idx:02d}")
        mir["id"] = f"{mir['_mirrored_from']}_mirror"
        mir["zone"] = opp_zone

        shape = str(base.get("shape") or "soft_rect").lower()
        mk = str((base.get("mark") or {}).get("kind") or base.get("mark_kind") or "").lower()
        is_text_like = (shape == "text") or (shape == "mark" and mk == "stencil_box")
        do_flip_x = bool(base["mirror_flip_x"]) if ("mirror_flip_x" in base and base["mirror_flip_x"] is not None) else (not is_text_like)

        if do_flip_x:
            mir["flip_x"] = not bool(base.get("flip_x", False))
            if base.get("rotation_deg"):
                mir["rotation_deg"] = -float(base["rotation_deg"])

        if isinstance(base.get("custom_frame"), dict):
            cf = dict(base["custom_frame"])
            if isinstance(cf.get("n_proj"), (list, tuple)) and len(cf["n_proj"]) == 3:
                nx, ny, nz = [float(c) for c in cf["n_proj"]]
                cf["n_proj"] = [nx, -ny, nz]
            if isinstance(cf.get("t_v"), (list, tuple)) and len(cf["t_v"]) == 3:
                vx, vy, vz = [float(c) for c in cf["t_v"]]
                cf["t_v"] = [vx, -vy, vz]
            if isinstance(cf.get("t_u"), (list, tuple)) and len(cf["t_u"]) == 3:
                ux, uy, uz = [float(c) for c in cf["t_u"]]
                cf["t_u"] = [-ux, uy, -uz]
            mir["custom_frame"] = cf
        if isinstance(base.get("bounds"), (list, tuple)) and len(base["bounds"]) == 4:
            u0, u1, v0, v1 = [float(x) for x in base["bounds"]]
            mir["bounds"] = [round(-u1, 5), round(-u0, 5), round(v0, 5), round(v1, 5)]
        if isinstance(base.get("offset"), (list, tuple)) and len(base["offset"]) == 2:
            du, dv = float(base["offset"][0]), float(base["offset"][1])
            mir["offset"] = [round(-du, 5), round(dv, 5)]
        if "z_order" in base:
            mir["z_order"] = int(base["z_order"])
        out.append(mir)
    return out


def _find_truetype_font(font_hint=None, size_px=120):
    """Resolve crisp TrueType/OpenType font across Windows/Linux/macOS with graceful fallback."""
    if font_hint and os.path.isfile(str(font_hint)):
        try:
            return ImageFont.truetype(str(font_hint), size_px)
        except Exception:
            pass
    hint = str(font_hint or "bold").lower()
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    cand_map = {
        "mono":    ["consolab.ttf", "lucon.ttf", "courbd.ttf", "DejaVuSansMono-Bold.ttf"],
        "stencil": ["STENCIL.TTF", "impact.ttf", "bahnschrift.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"],
        "serif":   ["georgiab.ttf", "timesbd.ttf", "DejaVuSerif-Bold.ttf"],
        "zh":      ["msyhbd.ttc", "simhei.ttf", "msyh.ttc", "NotoSansCJK-Bold.ttc"],
        "sans":    ["bahnschrift.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"],
        "bold":    ["bahnschrift.ttf", "arialbd.ttf", "segoeuib.ttf", "impact.ttf", "DejaVuSans-Bold.ttf"],
    }
    cands = list(cand_map.get(hint, cand_map["bold"])) + ["bahnschrift.ttf", "arialbd.ttf", "msyhbd.ttc", "DejaVuSans-Bold.ttf"]
    search_dirs = [win_fonts, Path("/usr/share/fonts/truetype/dejavu"), Path("/System/Library/Fonts")]
    for cname in cands:
        for sd in search_dirs:
            fp = sd / cname
            if fp.is_file():
                try:
                    return ImageFont.truetype(str(fp), size_px)
                except Exception:
                    continue
        try:
            return ImageFont.truetype(cname, size_px)
        except Exception:
            continue
    return ImageFont.load_default()


def _chamfered_poly(x0, y0, x1, y1, cut):
    c = max(0.0, min(float(cut), (x1 - x0) * 0.45, (y1 - y0) * 0.45))
    if c < 1.0:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return [
        (x0 + c, y0), (x1 - c, y0), (x1, y0 + c), (x1, y1 - c),
        (x1 - c, y1), (x0 + c, y1), (x0, y1 - c), (x0, y0 + c),
    ]


def _render_vector_text_decal(dec, palette_rgb):
    """
    Declarative vector typography decal renderer (`shape: "text"`, zero external PNG required).
    Supports multi-line text, tracking, stroke outline, and optional chamfered backing plate/border.
    """
    txt = str(dec.get("text") or dec.get("id") or "01")
    lines = txt.splitlines() or [txt]
    has_cjk = any(ord(ch) > 0x2E80 for ch in txt)
    font_hint = dec.get("font") or ("zh" if has_cjk else "bold")
    fg_col = _resolve_color_rgb(dec.get("text_color") or dec.get("color"), palette_rgb, palette_rgb["primary_base"])
    stroke_w = int(dec.get("stroke_width", 0))
    stroke_col = _resolve_color_rgb(dec.get("stroke_color"), palette_rgb, palette_rgb["dark_frame"]) if stroke_w > 0 else None
    bg_col = _resolve_color_rgb(dec.get("bg_color"), palette_rgb, palette_rgb["dark_frame"]) if dec.get("bg_color") is not None else None
    bg_alpha = int(round(max(0.0, min(1.0, float(dec.get("bg_alpha", 0.92)))) * 255))
    bd_col = _resolve_color_rgb(dec.get("border_color"), palette_rgb, palette_rgb["accent_stripe"]) if dec.get("border_color") is not None else None
    bd_w = int(dec.get("border_width", 10 if bd_col else 0))
    tracking = float(dec.get("tracking", 0.06))
    pad_frac = float(dec.get("pad", 0.14 if (bg_col or bd_col) else 0.08))

    font_px = 220
    font = _find_truetype_font(font_hint, font_px)
    tmp_draw = ImageDraw.Draw(Image.new("RGBA", (16, 16), (0, 0, 0, 0)))

    def _measure_line(s):
        if not s:
            return 0, font_px
        tw = 0.0
        mh = 0.0
        trk_px = font_px * tracking
        for ci, ch in enumerate(s):
            bb = tmp_draw.textbbox((0, 0), ch, font=font, stroke_width=stroke_w)
            cw = max(bb[2] - bb[0], font_px * 0.28 if ch == " " else 1)
            ch_h = bb[3] - bb[1]
            tw += cw + (trk_px if ci < len(s) - 1 else 0.0)
            mh = max(mh, ch_h)
        return int(math.ceil(tw)), max(int(math.ceil(mh)), int(font_px * 0.72))

    line_metrics = [_measure_line(ln) for ln in lines]
    max_lw = max(m[0] for m in line_metrics)
    line_gap = int(font_px * 0.22)
    tot_h = sum(m[1] for m in line_metrics) + line_gap * (len(lines) - 1)

    pad_x = max(24, int(max_lw * pad_frac + bd_w * 2))
    pad_y = max(24, int(tot_h * (pad_frac + 0.06) + bd_w * 2))
    W = max(128, max_lw + pad_x * 2)
    H = max(96, tot_h + pad_y * 2)

    req_aspect = dec.get("aspect")
    if req_aspect:
        ra = max(0.2, min(12.0, float(req_aspect)))
        cur_a = W / float(H)
        if ra > cur_a:
            W = int(round(H * ra))
        else:
            H = int(round(W / ra))

    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    margin = max(6, int(min(W, H) * 0.03))
    cut_px = float(dec.get("bg_cut", 0.14)) * min(W, H)

    if bg_col is not None:
        poly = _chamfered_poly(margin, margin, W - margin, H - margin, cut_px)
        dr.polygon(poly, fill=(*bg_col, bg_alpha))
    if bd_col is not None and bd_w > 0:
        poly = _chamfered_poly(margin, margin, W - margin, H - margin, cut_px)
        dr.line(poly + [poly[0]], fill=(*bd_col, 255), width=max(2, bd_w), joint="curve")

    y_cur = (H - tot_h) * 0.5
    trk_px = font_px * tracking
    for ln, (lw, lh) in zip(lines, line_metrics):
        x_cur = (W - lw) * 0.5
        for ci, ch in enumerate(ln):
            bb = dr.textbbox((0, 0), ch, font=font, stroke_width=stroke_w)
            cw = max(bb[2] - bb[0], font_px * 0.28 if ch == " " else 1)
            dr.text(
                (x_cur - bb[0], y_cur - bb[1] + (lh - (bb[3] - bb[1])) * 0.5),
                ch, font=font, fill=(*fg_col, 255),
                stroke_width=stroke_w, stroke_fill=((*stroke_col, 255) if stroke_col else None),
            )
            x_cur += cw + (trk_px if ci < len(ln) - 1 else 0.0)
        y_cur += lh + line_gap

    # Scale cleanly to <= 1536px max dim
    if max(W, H) > 1536:
        sc = 1536.0 / max(W, H)
        im = im.resize((max(32, int(round(W * sc))), max(32, int(round(H * sc)))), Image.Resampling.LANCZOS)
    return im


def _render_vector_mark_decal(dec, palette_rgb):
    """
    Declarative parametric military/tactical vector mark renderer (`shape: "mark"`, zero external PNG).
    Supported kinds: plate | frame | chevron | arrow | hazard_band | bands | star | stencil_box | ticks
    """
    mk = dict(dec.get("mark") or {})
    kind = str(mk.get("kind") or dec.get("mark_kind") or "frame").lower()
    col1 = _resolve_color_rgb(mk.get("color") or dec.get("color"), palette_rgb, palette_rgb["accent_stripe"])
    col2 = _resolve_color_rgb(mk.get("secondary_color") or dec.get("secondary_color"), palette_rgb, palette_rgb["dark_frame"])
    bg_col = _resolve_color_rgb(mk.get("bg_color") or dec.get("bg_color"), palette_rgb, palette_rgb["dark_frame"]) if (mk.get("bg_color") or dec.get("bg_color")) is not None else None

    default_aspects = {
        "plate": 2.2, "frame": 2.2, "hazard_band": 4.0, "bands": 2.5,
        "chevron": 1.35, "arrow": 2.0, "star": 1.0, "stencil_box": 2.4, "ticks": 5.0,
    }
    aspect = max(0.2, min(12.0, float(mk.get("aspect") or dec.get("aspect") or default_aspects.get(kind, 1.5))))
    # 2x supersampled canvas for ultra-crisp anti-aliased vector edges
    base_s = 1024
    if aspect >= 1.0:
        W, H = base_s, max(160, int(round(base_s / aspect)))
    else:
        H, W = base_s, max(160, int(round(base_s * aspect)))

    SS = 2
    sw, sh = W * SS, H * SS
    im = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    m = int(min(sw, sh) * 0.06)
    cut = float(mk.get("cut", 0.14)) * min(sw, sh)
    lw = max(4, int(float(mk.get("line", 0.06)) * min(sw, sh)))

    if kind == "plate":
        poly = _chamfered_poly(m, m, sw - m, sh - m, cut)
        dr.polygon(poly, fill=(*col1, 255))
        if mk.get("border_color") or dec.get("border_color"):
            bc = _resolve_color_rgb(mk.get("border_color") or dec.get("border_color"), palette_rgb, palette_rgb["trim_highlight"])
            dr.line(poly + [poly[0]], fill=(*bc, 255), width=lw, joint="curve")
    elif kind == "frame":
        poly = _chamfered_poly(m, m, sw - m, sh - m, cut)
        if bg_col is not None:
            dr.polygon(poly, fill=(*bg_col, int(round(float(mk.get("bg_alpha", 0.78)) * 255))))
        dr.line(poly + [poly[0]], fill=(*col1, 255), width=lw, joint="curve")
    elif kind == "chevron":
        count = max(1, min(4, int(mk.get("count", 2))))
        direction = str(mk.get("direction", "up")).lower()
        gap_f = float(mk.get("gap", 0.22))
        span_x = sw - 2 * m
        span_y = sh - 2 * m
        step = (span_y * gap_f) if direction in ("up", "down") else (span_x * gap_f)
        for i in range(count):
            off = (i - (count - 1) * 0.5) * step
            if direction == "up":
                pts = [(m, sh * 0.62 + off), (sw * 0.5, sh * 0.28 + off), (sw - m, sh * 0.62 + off)]
            elif direction == "down":
                pts = [(m, sh * 0.38 + off), (sw * 0.5, sh * 0.72 + off), (sw - m, sh * 0.38 + off)]
            elif direction == "right":
                pts = [(sw * 0.38 + off, m), (sw * 0.72 + off, sh * 0.5), (sw * 0.38 + off, sh - m)]
            else:
                pts = [(sw * 0.62 + off, m), (sw * 0.28 + off, sh * 0.5), (sw * 0.62 + off, sh - m)]
            dr.line(pts, fill=(*col1, 255), width=max(lw, int(min(sw, sh) * 0.11)), joint="curve")
    elif kind == "arrow":
        direction = str(mk.get("direction", "right")).lower()
        cy, cx = sh * 0.5, sw * 0.5
        tw = sh * 0.16
        hw = sh * 0.38
        pts = [
            (m, cy - tw), (sw * 0.56, cy - tw), (sw * 0.56, cy - hw),
            (sw - m, cy),
            (sw * 0.56, cy + hw), (sw * 0.56, cy + tw), (m, cy + tw),
        ]
        dr.polygon(pts, fill=(*col1, 255))
        if direction == "left":
            im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        elif direction == "up":
            im = im.rotate(90, expand=True)
        elif direction == "down":
            im = im.rotate(-90, expand=True)
    elif kind == "hazard_band":
        count = max(2, int(mk.get("count", 8)))
        slant = float(mk.get("slant", 0.55))
        yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
        u = xx / float(sw)
        v = yy / float(sh)
        phase = ((u * count + v * (slant * count * (sh / float(sw)))) % 1.0)
        stripe_a = (phase < 0.5).astype(np.float32)
        arr = np.zeros((sh, sw, 4), dtype=np.uint8)
        for ch in range(3):
            arr[:, :, ch] = np.clip(col1[ch] * stripe_a + col2[ch] * (1.0 - stripe_a), 0, 255).astype(np.uint8)
        arr[:, :, 3] = 255
        # Clean inner clip margin
        arr[:m, :, 3] = 0; arr[-m:, :, 3] = 0; arr[:, :m, 3] = 0; arr[:, -m:, 3] = 0
        im = Image.fromarray(arr, "RGBA")
    elif kind == "bands":
        count = max(1, min(8, int(mk.get("count", 3))))
        orient = str(mk.get("orientation", "vertical")).lower()
        gap_ratio = max(0.15, min(0.85, float(mk.get("gap", 0.45))))
        if orient == "horizontal":
            tot = sh - 2 * m
            cell = tot / float(count)
            bh = cell * (1.0 - gap_ratio * 0.65)
            for i in range(count):
                y0 = m + i * cell + (cell - bh) * 0.5
                dr.rectangle([m, y0, sw - m, y0 + bh], fill=(*col1, 255))
        else:
            tot = sw - 2 * m
            cell = tot / float(count)
            bw = cell * (1.0 - gap_ratio * 0.65)
            for i in range(count):
                x0 = m + i * cell + (cell - bw) * 0.5
                dr.rectangle([x0, m, x0 + bw, sh - m], fill=(*col1, 255))
    elif kind == "star":
        n_pts = max(4, min(12, int(mk.get("points", 5))))
        inner_r = float(mk.get("inner_ratio", 0.382 if n_pts == 5 else 0.35))
        r_out = min(sw, sh) * 0.44
        r_in = r_out * inner_r
        cx, cy = sw * 0.5, sh * 0.5
        pts = []
        for k in range(n_pts * 2):
            ang = -math.pi * 0.5 + k * math.pi / n_pts
            rr = r_out if (k % 2 == 0) else r_in
            pts.append((cx + math.cos(ang) * rr, cy + math.sin(ang) * rr))
        dr.polygon(pts, fill=(*col1, 255))
        if mk.get("border_color") or dec.get("border_color"):
            bc = _resolve_color_rgb(mk.get("border_color") or dec.get("border_color"), palette_rgb, palette_rgb["trim_highlight"])
            dr.line(pts + [pts[0]], fill=(*bc, 255), width=max(4, lw // 2), joint="curve")
    elif kind == "stencil_box":
        poly = _chamfered_poly(m, m, sw - m, sh - m, cut)
        dr.polygon(poly, fill=(*(bg_col or col2), 235))
        dr.line(poly + [poly[0]], fill=(*col1, 255), width=lw, joint="curve")
        # Top accent header bar
        hdr_h = int((sh - 2 * m) * 0.34)
        dr.rectangle([m + lw, m + lw, sw - m - lw, m + hdr_h], fill=(*col1, 255))
        hdr_txt = str(mk.get("header") or dec.get("header") or "CAUTION")
        sub_txt = str(mk.get("subtext") or dec.get("text") or "NO STEP // ARMOR PANEL")
        f_hdr = _find_truetype_font("bold", max(36, int(hdr_h * 0.62)))
        f_sub = _find_truetype_font("mono", max(32, int((sh - 2 * m - hdr_h) * 0.42)))
        b1 = dr.textbbox((0, 0), hdr_txt, font=f_hdr)
        dr.text(((sw - (b1[2] - b1[0])) * 0.5 - b1[0], m + (hdr_h - (b1[3] - b1[1])) * 0.5 - b1[1]), hdr_txt, font=f_hdr, fill=(*col2, 255))
        b2 = dr.textbbox((0, 0), sub_txt, font=f_sub)
        dr.text(((sw - (b2[2] - b2[0])) * 0.5 - b2[0], m + hdr_h + ((sh - 2 * m - hdr_h) - (b2[3] - b2[1])) * 0.5 - b2[1]), sub_txt, font=f_sub, fill=(*col1, 255))
    elif kind == "ticks":
        count = max(5, min(40, int(mk.get("count", 17))))
        dr.line([(m, sh - m), (sw - m, sh - m)], fill=(*col1, 255), width=lw)
        for i in range(count):
            x = m + (sw - 2 * m) * (i / float(count - 1))
            is_maj = (i % 4 == 0)
            th = (sh - 2 * m) * (0.72 if is_maj else 0.40)
            dr.line([(x, sh - m), (x, sh - m - th)], fill=(*col1, 255), width=lw if is_maj else max(2, lw // 2))

    return im.resize((W, H), Image.Resampling.LANCZOS)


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
    """Convert 8-bit sRGB (0..255) to Blender scene-linear RGBA tuple."""
    out = []
    for c in rgb[:3]:
        s = max(0.0, min(1.0, float(c) / 255.0))
        lin = s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4
        out.append(lin)
    return (out[0], out[1], out[2], 1.0)


def _auto_pattern_for_style(style_name):
    mapping = {
        "itasha_clean": "clean_split",
        "astral_elegance": "geometric_split",
        "cyber_mecha": "mecha_hex_livery",
        "racing_livery": "racing_stripe",
        "splinter_camo": "digital_pixel_camo",
        "historical_realistic": "organic_camo",
        "stealth_blackgold": "solid_tactical",
        "bare_metal_ace": "bare_metal_paneled",
    }
    return mapping.get(style_name or "itasha_clean", "clean_split")


def _load_palette_and_style(spec):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_skin_toolkit import load_design_blueprint, resolve_style_combo

    vtype = spec.get("vehicle_type", "ground")
    bp_path = spec.get("blueprint_path")
    palette_rgb = {
        "primary_base": (235, 240, 246),
        "secondary_panel": (178, 206, 232),
        "dark_frame": (34, 42, 56),
        "accent_stripe": (78, 178, 224),
        "trim_highlight": (218, 194, 142),
    }
    wheel_rgb = {
        "tire_rubber": (26, 28, 32),
        "hub_body": (44, 52, 66),
        "hub_outer_lip": (78, 178, 224),
        "hub_bolt_cap": (218, 194, 142),
    }
    style_key = spec.get("style") or "itasha_clean"
    pbr_key = spec.get("pbr_preset")

    if bp_path and os.path.isfile(bp_path):
        bp = load_design_blueprint(bp_path)
        palette_rgb.update(bp["colors_rgb"])
        wheel_rgb.update(bp["wheel_rgb"])
        if not spec.get("style") or spec.get("style") == "auto":
            style_key = bp["style"]
        if not spec.get("pbr_preset") or spec.get("pbr_preset") == "auto":
            pbr_key = bp["pbr_preset"]

    style_key, _, pbr_key, _ = resolve_style_combo(style_key, pbr_key, vehicle_type=vtype)

    ov = spec.get("palette_override") or {}
    for role in list(palette_rgb.keys()):
        if ov.get(role) is not None:
            palette_rgb[role] = _resolve_color_rgb(ov[role], palette_rgb, palette_rgb[role])
    wov = spec.get("wheel_override") or {}
    for role in list(wheel_rgb.keys()):
        if wov.get(role) is not None:
            wheel_rgb[role] = _resolve_color_rgb(wov[role], palette_rgb, wheel_rgb[role])

    return palette_rgb, wheel_rgb, style_key, pbr_key


def _prepare_decal_textures(spec, palette_rgb, prep_dir, cached_decals_by_idx=None):
    """
    Pre-renders every decal into clean, aspect-locked sRGB color PNG + linear alpha mask PNG.
    Supports SHA-256 incremental cache: decals present in cached_decals_by_idx whose src PNGs
    still exist are reused directly without re-encoding.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_skin_toolkit import radial_soft_mask

    prep_dir = Path(prep_dir)
    prep_dir.mkdir(parents=True, exist_ok=True)
    cached_decals_by_idx = cached_decals_by_idx or {}
    prepared = []

    for idx, dec in enumerate(spec.get("decals") or []):
        did = re.sub(r'[^a-zA-Z0-9_\-]+', '_', str(dec.get("id") or f"decal_{idx:02d}"))
        shape = str(dec.get("shape") or "soft_rect").lower()
        img_path = dec.get("image")
        feather = float(dec.get("feather", 0.03 if shape in ("circle", "ring") else 0.22))
        flip_x = bool(dec.get("flip_x", False))
        flip_y = bool(dec.get("flip_y", False))
        rot_deg = float(dec.get("rotation_deg", 0.0))

        c_out = prep_dir / f"{idx:02d}_{did}_src_c.png"
        m_out = prep_dir / f"{idx:02d}_{did}_src_m.png"

        # Fast path: reuse prepared decal & cached bake manifest entry if SHA-256 matched
        c_entry = cached_decals_by_idx.get(idx)
        if c_entry is not None and c_out.is_file() and m_out.is_file():
            prepared.append({
                "index": idx, "id": did, "spec": dec,
                "src_c": str(c_out), "src_m": str(m_out),
                "aspect": float(c_entry.get("aspect", 1.0)),
                "is_circle": shape in ("circle", "ring"),
                "cached": True,
                "cache_key": c_entry["cache_key"],
                "cached_manifest": c_entry,
            })
            continue

        if shape == "ring":
            S = 1024
            bg_col = _resolve_color_rgb(dec.get("circle_bg_color"), palette_rgb, palette_rgb["dark_frame"])
            bd_col = _resolve_color_rgb(dec.get("circle_border_color"), palette_rgb, palette_rgb["accent_stripe"])
            ring_w = max(0.015, min(0.25, float(dec.get("circle_border_width", 0.045))))
            yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
            r = np.sqrt(((xx / S - 0.5) * 2.0) ** 2 + ((yy / S - 0.5) * 2.0) ** 2)
            # Outer ring + subtle inner concentric ring (fits inside r <= 0.94 so 6% padding stays clear)
            r_out = 0.94
            r_in = r_out - ring_w * 2.0
            r_mid_o = r_out * 0.72
            r_mid_i = r_mid_o - ring_w * 1.1
            aa = 0.012
            m_outer = np.clip((r_out - r) / aa, 0, 1) * np.clip((r - r_in) / aa, 0, 1)
            m_inner = np.clip((r_mid_o - r) / aa, 0, 1) * np.clip((r - r_mid_i) / aa, 0, 1)
            alpha = np.clip(np.maximum(m_outer, m_inner * 0.85), 0.0, 1.0)
            rgb = np.zeros((S, S, 3), dtype=np.uint8)
            rgb[:, :] = bd_col
            if dec.get("circle_fill_bg", False):
                m_bg = np.clip((r_out - r) / aa, 0, 1)
                bg_arr = np.broadcast_to(np.array(bg_col, dtype=np.float32), (S, S, 3))
                bd_arr = np.broadcast_to(np.array(bd_col, dtype=np.float32), (S, S, 3))
                mix = np.clip(np.maximum(m_outer, m_inner), 0, 1)[:, :, None]
                rgb = np.clip(bg_arr * (1.0 - mix) + bd_arr * mix, 0, 255).astype(np.uint8)
                alpha = m_bg
            Image.fromarray(rgb, "RGB").save(str(c_out))
            Image.fromarray(np.clip(alpha * 255, 0, 255).astype(np.uint8), "L").save(str(m_out))
            prepared.append({
                "index": idx, "id": did, "spec": dec,
                "src_c": str(c_out), "src_m": str(m_out),
                "aspect": 1.0, "is_circle": True,
            })
            continue

        if shape in ("text", "mark"):
            im = _render_vector_text_decal(dec, palette_rgb) if shape == "text" else _render_vector_mark_decal(dec, palette_rgb)
            if flip_x:
                im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            if flip_y:
                im = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            if abs(rot_deg) > 1e-3:
                im = im.rotate(rot_deg, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(0, 0, 0, 0))
            arr = np.array(im, dtype=np.uint8)
            rgb = arr[:, :, :3]
            alpha = arr[:, :, 3]
            valid_px = rgb[alpha > 20]
            fill_col = valid_px.mean(axis=0).astype(np.uint8) if len(valid_px) > 0 else np.array(palette_rgb["primary_base"], dtype=np.uint8)
            rgb_clean = np.where(alpha[:, :, None] > 4, rgb, fill_col[None, None, :])
            Image.fromarray(rgb_clean, "RGB").save(str(c_out))
            Image.fromarray(alpha, "L").save(str(m_out))
            prepared.append({
                "index": idx, "id": did, "spec": dec,
                "src_c": str(c_out), "src_m": str(m_out),
                "aspect": round(float(im.size[0]) / max(1.0, float(im.size[1])), 5),
                "is_circle": False,
            })
            continue

        if not img_path or not os.path.isfile(img_path):
            raise SystemExit(f"ERROR: Decal '{did}' image not found: {img_path}")

        im = Image.open(img_path).convert("RGBA")
        if flip_x:
            im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if flip_y:
            im = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

        # Cap max dimension at 2048px to keep GPU baking fast & crisp
        max_dim = max(im.size)
        if max_dim > 2048:
            sc = 2048.0 / max_dim
            im = im.resize((max(16, int(round(im.size[0] * sc))), max(16, int(round(im.size[1] * sc)))), Image.Resampling.LANCZOS)

        if shape == "circle":
            # Mathematically exact 1:1 circular medallion with 4% safe padding inside square canvas
            S = min(1536, max(512, min(im.size)))
            # Center-crop (cover) or fit (contain) inside inner circle
            w0, h0 = im.size
            fit_mode = str(dec.get("circle_fit", "cover")).lower()
            bg_col = _resolve_color_rgb(dec.get("circle_bg_color"), palette_rgb, palette_rgb["dark_frame"])
            canvas = Image.new("RGBA", (S, S), (*bg_col, 255))

            inner_px = int(round(S * 0.92))
            if fit_mode == "contain":
                sc = min(inner_px / w0, inner_px / h0)
            else:
                sc = max(inner_px / w0, inner_px / h0)
            nw, nh = max(8, int(round(w0 * sc))), max(8, int(round(h0 * sc)))
            im_rs = im.resize((nw, nh), Image.Resampling.LANCZOS)
            px = (S - nw) // 2
            py = (S - nh) // 2
            canvas.alpha_composite(im_rs, (px, py))

            if abs(rot_deg) > 1e-3:
                canvas = canvas.rotate(rot_deg, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(*bg_col, 255))

            yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
            r = np.sqrt(((xx / S - 0.5) * 2.0) ** 2 + ((yy / S - 0.5) * 2.0) ** 2)
            r_lim = 0.94  # 6% guard padding prevents CLIP edge quantization notch
            aa = max(0.008, feather)
            circle_alpha = np.clip((r_lim - r) / aa, 0.0, 1.0)
            circle_alpha = circle_alpha * circle_alpha * (3.0 - 2.0 * circle_alpha)

            rgb = np.array(canvas.convert("RGB"), dtype=np.float32)
            bd_w = float(dec.get("circle_border_width", 0.035))
            if bd_w > 0 and dec.get("circle_border_color") is not None:
                bd_col = np.array(_resolve_color_rgb(dec.get("circle_border_color"), palette_rgb, palette_rgb["accent_stripe"]), dtype=np.float32)
                r_in = r_lim - bd_w * 2.0
                ring_m = np.clip((r_lim - r) / 0.012, 0, 1) * np.clip((r - r_in) / 0.012, 0, 1)
                rgb = rgb * (1.0 - ring_m[:, :, None]) + bd_col[None, None, :] * ring_m[:, :, None]

            Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").save(str(c_out))
            Image.fromarray(np.clip(circle_alpha * 255, 0, 255).astype(np.uint8), "L").save(str(m_out))
            prepared.append({
                "index": idx, "id": did, "spec": dec,
                "src_c": str(c_out), "src_m": str(m_out),
                "aspect": 1.0, "is_circle": True,
            })
        else:
            # soft_rect / portrait / full_rect (preserves native aspect ratio!)
            if shape in ("soft_rect", "portrait") and feather > 0.001:
                im = radial_soft_mask(im, rx=0.49, ry=0.49, feather=feather)
            else:
                # Add a 2% transparent margin around full_rect so CLIP never bleeds border pixels
                arr = np.array(im, dtype=np.uint8)
                h, w = arr.shape[:2]
                mx, my = max(2, int(w * 0.015)), max(2, int(h * 0.015))
                arr[:my, :, 3] = 0
                arr[-my:, :, 3] = 0
                arr[:, :mx, 3] = 0
                arr[:, -mx:, 3] = 0
                im = Image.fromarray(arr, "RGBA")

            if abs(rot_deg) > 1e-3:
                im = im.rotate(rot_deg, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(0, 0, 0, 0))

            arr = np.array(im, dtype=np.uint8)
            rgb = arr[:, :, :3]
            alpha = arr[:, :, 3]

            # Bleed valid RGB colors slightly into zero-alpha border to prevent dark halo under bilinear filtering
            if (alpha < 255).any():
                # Fill transparent RGB with edge mean color (or base coat tint)
                valid_px = rgb[alpha > 20]
                fill_col = valid_px.mean(axis=0).astype(np.uint8) if len(valid_px) > 0 else np.array(palette_rgb["primary_base"], dtype=np.uint8)
                rgb_clean = np.where(alpha[:, :, None] > 4, rgb, fill_col[None, None, :])
            else:
                rgb_clean = rgb

            Image.fromarray(rgb_clean, "RGB").save(str(c_out))
            Image.fromarray(alpha, "L").save(str(m_out))
            prepared.append({
                "index": idx, "id": did, "spec": dec,
                "src_c": str(c_out), "src_m": str(m_out),
                "aspect": round(float(im.size[0]) / max(1.0, float(im.size[1])), 5),
                "is_circle": False,
            })

    return prepared


def _cmd_init_spec(args):
    prof = json.loads(Path(args.profile).read_text(encoding="utf-8-sig"))
    vtype = prof.get("vehicle_type", "ground")
    unit_id = prof.get("unit_id", "vehicle")
    skin_name = args.skin_name or f"{unit_id}_custom"

    style = "itasha_clean"
    pbr_preset = "air_itasha_silk" if vtype == "air" else "gloss_porcelain"
    bp_path = args.blueprint
    if bp_path and os.path.isfile(bp_path):
        bp = json.loads(Path(bp_path).read_text(encoding="utf-8-sig"))
        style = bp.get("selected", {}).get("style", style)
        pbr_preset = bp.get("selected", {}).get("pbr_preset", pbr_preset)

    safe_zones = prof.get("safe_zones") or {}
    zones_hint = {}
    for zn, zi in safe_zones.items():
        zones_hint[zn] = {
            "target": zi["target"],
            "valid_area_m2": zi["valid_area_m2"],
            "safe_rect_wh": [zi["safe_rect"]["width"], zi["safe_rect"]["height"]],
            "safe_circle_max_radius": zi["safe_circle"]["max_radius"],
        }

    spec = {
        "schema_version": "1.0",
        "unit_id": unit_id,
        "vehicle_type": vtype,
        "skin_name": skin_name,
        "profile_path": str(Path(args.profile).resolve()),
        "blueprint_path": str(Path(bp_path).resolve()) if bp_path else None,
        "style": style,
        "pbr_preset": pbr_preset,
        "palette_override": {
            "primary_base": None,
            "secondary_panel": None,
            "dark_frame": None,
            "accent_stripe": None,
            "trim_highlight": None,
        },
        "base_coat": {
            "pattern": "auto",
            "protect_uv_conflicts": True,
            "panel_lines_mode": "pure_normal" if vtype == "air" else "micro_detail",
            "hazard_stripes": False,
            "use_radial_wheels": True,
        },
        "weathering": {
            "enabled": style in ("historical_realistic", "bare_metal_ace"),
            "panel_variation": 0.05 if style == "bare_metal_ace" else (0.035 if style == "historical_realistic" else 0.0),
            "chipping_strength": 0.45 if style == "historical_realistic" else 0.0,
            "dirt_strength": 0.25 if style == "historical_realistic" else 0.0,
            "grime_strength": 0.30 if style in ("historical_realistic", "bare_metal_ace") else 0.0,
        },
        "afterburner": "off" if vtype != "air" else ("none" if style == "bare_metal_ace" else "auto"),
        "preserve_native_regions": [],
        "extra_units": [],
        "_available_zones_hint": zones_hint,
        "decals": [],
    }
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"INIT_SPEC_OK: {out_p} (unit={unit_id}, type={vtype}, safe_zones={list(zones_hint.keys())})")


def _compute_cache_keys(spec, prof, res_max, palette_rgb, wheel_rgb, style_key):
    """Compute deterministic SHA-256 cache keys for base_coat and each individual decal."""
    from wt_skin_toolkit import sha256_file, sha256_json

    blend_p = prof.get("base_blend")
    blend_sig = None
    if blend_p and os.path.isfile(blend_p):
        st = os.stat(blend_p)
        blend_sig = [str(Path(blend_p).name), st.st_size, int(st.st_mtime)]

    base_coat_cfg = spec.get("base_coat") or {}
    pattern = base_coat_cfg.get("pattern", "auto")
    if pattern == "auto":
        pattern = _auto_pattern_for_style(style_key)

    base_key = sha256_json({
        "v": 2,
        "blend": blend_sig,
        "res": int(res_max),
        "vtype": prof.get("vehicle_type"),
        "pattern": pattern,
        "palette_rgb": palette_rgb,
        "wheel_rgb": wheel_rgb,
        "hazard_stripes": bool(base_coat_cfg.get("hazard_stripes", False)),
        "use_radial_wheels": bool(base_coat_cfg.get("use_radial_wheels", True)),
        "wheel_y_gate": base_coat_cfg.get("wheel_y_gate"),
        "wheel_outer_only": bool(base_coat_cfg.get("wheel_outer_only", False)),
        "wheels": prof.get("detected_wheels") or [],
    })

    decal_keys = {}
    safe_zones = prof.get("safe_zones") or {}
    for idx, dec in enumerate(spec.get("decals") or []):
        did = re.sub(r'[^a-zA-Z0-9_\-]+', '_', str(dec.get("id") or f"decal_{idx:02d}"))
        shape = str(dec.get("shape") or "soft_rect").lower()
        img_p = dec.get("image")
        img_hash = sha256_file(img_p) if (shape not in ("ring", "text", "mark") and img_p) else None
        zone = str(dec.get("zone") or "engine_deck")
        decal_keys[idx] = sha256_json({
            "v": 3,
            "blend": blend_sig,
            "res": int(res_max),
            "id": did,
            "zone": zone,
            "zone_info": safe_zones.get(zone),
            "target": dec.get("target"),
            "shape": shape,
            "img_hash": img_hash,
            "text": dec.get("text"),
            "text_color": dec.get("text_color"),
            "font": dec.get("font"),
            "tracking": dec.get("tracking"),
            "stroke_color": dec.get("stroke_color"),
            "stroke_width": dec.get("stroke_width"),
            "bg_color": dec.get("bg_color"),
            "bg_alpha": dec.get("bg_alpha"),
            "bg_cut": dec.get("bg_cut"),
            "border_color": dec.get("border_color"),
            "border_width": dec.get("border_width"),
            "pad": dec.get("pad"),
            "aspect": dec.get("aspect"),
            "mark": dec.get("mark"),
            "mark_kind": dec.get("mark_kind"),
            "header": dec.get("header"),
            "color": dec.get("color"),
            "secondary_color": dec.get("secondary_color"),
            "placement": dec.get("placement"),
            "bounds": dec.get("bounds"),
            "scale": dec.get("scale", 0.90),
            "offset": dec.get("offset") or [0.0, 0.0],
            "fit": dec.get("fit") or "contain",
            "rotation_deg": dec.get("rotation_deg", 0.0),
            "feather": dec.get("feather"),
            "flip_x": bool(dec.get("flip_x", False)),
            "flip_y": bool(dec.get("flip_y", False)),
            "opacity": dec.get("opacity", 1.0),
            "normal_min": dec.get("normal_min"),
            "custom_frame": dec.get("custom_frame"),
            "circle_fit": dec.get("circle_fit"),
            "circle_bg_color": dec.get("circle_bg_color"),
            "circle_border_color": dec.get("circle_border_color"),
            "circle_border_width": dec.get("circle_border_width"),
            "circle_fill_bg": dec.get("circle_fill_bg"),
            "palette_primary": palette_rgb.get("primary_base"),
            "palette_dark": palette_rgb.get("dark_frame"),
            "palette_accent": palette_rgb.get("accent_stripe"),
            "palette_trim": palette_rgb.get("trim_highlight"),
        })
    return base_key, decal_keys


def _run_outer(args):
    t0 = time.time()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env
    from wt_skin_toolkit import run_subprocess_logged

    spec_path = Path(args.spec).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    # Expand symmetric `mirror_pair: true` decals transparently in memory (original file untouched)
    spec["decals"] = _expand_mirror_pair_decals(spec.get("decals") or [])
    prof_path = Path(spec["profile_path"])
    if not prof_path.is_file():
        raise SystemExit(f"ERROR: profile_path in spec not found: {prof_path}")
    prof = json.loads(prof_path.read_text(encoding="utf-8-sig"))

    inferred_work = args.work_dir or str(Path(prof["gltf_path"]).resolve().parent.parent.parent)
    env = resolve_env(blender_exe=args.blender_exe, work_dir=inferred_work)
    blender_exe = env["blender_exe"]
    if not blender_exe or not os.path.isfile(blender_exe):
        raise SystemExit("ERROR: Blender executable not found. Run wt_env.py --doctor or pass --blender-exe.")

    out_dir = Path(args.out_dir) if args.out_dir else (Path(prof["bake_dir"]) / f"spec_{spec.get('skin_name', 'custom')}")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "_logs" / "bake_blender.log"

    palette_rgb, wheel_rgb, style_key, pbr_key = _load_palette_and_style(spec)
    base_cache_key, decal_cache_keys = _compute_cache_keys(spec, prof, int(args.res), palette_rgb, wheel_rgb, style_key)

    # Check existing bake_manifest.json for SHA-256 incremental cache hits
    prev_manifest = None
    manifest_path = out_dir / "bake_manifest.json"
    if (not args.force) and manifest_path.is_file():
        try:
            prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except Exception:
            prev_manifest = None

    cached_parts = {}
    if prev_manifest and prev_manifest.get("base_cache_key") == base_cache_key:
        for role, pinfo in (prev_manifest.get("parts") or {}).items():
            req_files = [pinfo.get("base_c"), pinfo.get("zones_msk")]
            if pinfo.get("phys_msk"):
                req_files.append(pinfo.get("phys_msk"))
            if all(fp and os.path.isfile(fp) for fp in req_files):
                cached_parts[role] = pinfo

    cached_decals_by_idx = {}
    if prev_manifest:
        prev_by_key = {}
        for dm in (prev_manifest.get("decals") or []):
            ck = dm.get("cache_key")
            if ck and dm.get("baked_c") and dm.get("baked_m") and os.path.isfile(dm["baked_c"]) and os.path.isfile(dm["baked_m"]):
                prev_by_key[ck] = dm
        for idx, ck in decal_cache_keys.items():
            hit = prev_by_key.get(ck)
            if hit is not None:
                # Verify matching output filename slot for index/id
                dec = (spec.get("decals") or [])[idx]
                did = re.sub(r'[^a-zA-Z0-9_\-]+', '_', str(dec.get("id") or f"decal_{idx:02d}"))
                if hit.get("id") == did and int(hit.get("index", -1)) == idx:
                    cached_decals_by_idx[idx] = hit

    prepared_decals = _prepare_decal_textures(spec, palette_rgb, out_dir / "_prepared_decals", cached_decals_by_idx=cached_decals_by_idx)
    for pd in prepared_decals:
        pd["cache_key"] = decal_cache_keys[pd["index"]]

    # Determine expected parts count to check full zero-change short-circuit
    expected_roles = []
    pg = prof.get("primary_groups") or {}
    if pg.get("body", {}).get("slots"):
        expected_roles.append("body")
    if pg.get("turret", {}).get("slots"):
        expected_roles.append("turret")
    if pg.get("gun", {}).get("slots"):
        expected_roles.append("gun")
    for ak, ainfo in (prof.get("ground_addon_groups") or {}).items():
        if ainfo.get("faces", 0) >= 200 and ainfo.get("slots"):
            expected_roles.append(f"addon_{re.sub(r'[^a-zA-Z0-9_]+', '_', ak)}")

    all_parts_cached = bool(expected_roles) and all(r in cached_parts for r in expected_roles)
    all_decals_cached = all(pd.get("cached", False) for pd in prepared_decals)

    if all_parts_cached and all_decals_cached and prev_manifest is not None:
        # Zero-change fast path: update dynamic metadata (z_order / allow_* / pbr_preset) without launching Blender!
        updated_decals = []
        for pd in prepared_decals:
            dm = dict(pd["cached_manifest"])
            dec = pd["spec"]
            dm["z_order"] = int(dec.get("z_order", 10 + pd["index"]))
            dm["allow_uv_conflict"] = bool(dec.get("allow_uv_conflict", False))
            dm["allow_lr_mirror"] = bool(dec.get("allow_lr_mirror", False))
            updated_decals.append(dm)
        prev_manifest["pbr_preset"] = pbr_key
        prev_manifest["style"] = style_key
        prev_manifest["decals"] = updated_decals
        prev_manifest["cache_stats"] = {
            "parts_total": len(expected_roles), "parts_baked": 0, "parts_cached": len(expected_roles),
            "decals_total": len(prepared_decals), "decals_baked": 0, "decals_cached": len(prepared_decals),
        }
        manifest_path.write_text(json.dumps(prev_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        elapsed = round(time.time() - t0, 2)
        if args.brief:
            print(json.dumps({
                "ok": True, "step": "bake", "skin_name": spec.get("skin_name"),
                "elapsed_s": elapsed, "blender_skipped": True,
                "parts_total": len(expected_roles), "parts_baked": 0, "parts_cached": len(expected_roles),
                "decals_total": len(prepared_decals), "decals_baked": 0, "decals_cached": len(prepared_decals),
                "manifest": str(manifest_path),
            }, ensure_ascii=False))
        else:
            print(f"BAKE_CACHE_HIT_100% ({elapsed}s, skipped Blender): parts={len(expected_roles)}/{len(expected_roles)}, decals={len(prepared_decals)}/{len(prepared_decals)}")
            print(f"BAKE_COMPLETE :: manifest={manifest_path}")
        return

    job_cfg = {
        "spec_path": str(spec_path),
        "spec": spec,
        "profile": prof,
        "out_dir": str(out_dir),
        "res": int(args.res),
        "palette_rgb": palette_rgb,
        "wheel_rgb": wheel_rgb,
        "style": style_key,
        "pbr_preset": pbr_key,
        "base_cache_key": base_cache_key,
        "cached_parts": cached_parts,
        "prepared_decals": prepared_decals,
    }
    job_json = out_dir / "_bake_job.json"
    job_json.write_text(json.dumps(job_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    b_cmd = [
        blender_exe, "-b", "--python", str(Path(__file__).resolve()), "--",
        "--blender-inner",
        "--job-json", str(job_json),
    ]
    n_p_cached = sum(1 for r in expected_roles if r in cached_parts)
    n_d_cached = sum(1 for pd in prepared_decals if pd.get("cached", False))
    if not args.brief:
        print(f"LAUNCHING DECLARATIVE 3D BAKE: {spec.get('skin_name')} "
              f"(parts={len(expected_roles)-n_p_cached} bake/{n_p_cached} cached, "
              f"decals={len(prepared_decals)-n_d_cached} bake/{n_d_cached} cached, "
              f"pattern={spec.get('base_coat', {}).get('pattern', 'auto')})")

    res = run_subprocess_logged(b_cmd, log_path=str(log_path), brief=args.brief)
    if res.returncode != 0:
        raise SystemExit(f"ERROR: Blender declarative bake exited with code {res.returncode}")

    elapsed = round(time.time() - t0, 2)
    if args.brief:
        m_out = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        cs = m_out.get("cache_stats") or {}
        print(json.dumps({
            "ok": True, "step": "bake", "skin_name": spec.get("skin_name"),
            "elapsed_s": elapsed, "blender_skipped": False,
            "gpu_backend": m_out.get("gpu_backend"),
            "parts_total": cs.get("parts_total", len(expected_roles)),
            "parts_baked": cs.get("parts_baked", len(expected_roles) - n_p_cached),
            "parts_cached": cs.get("parts_cached", n_p_cached),
            "decals_total": cs.get("decals_total", len(prepared_decals)),
            "decals_baked": cs.get("decals_baked", len(prepared_decals) - n_d_cached),
            "decals_cached": cs.get("decals_cached", n_d_cached),
            "manifest": str(manifest_path),
            "log": str(log_path),
        }, ensure_ascii=False))
    else:
        print(f"BAKE_COMPLETE ({elapsed}s) :: manifest={manifest_path}")


def _run_blender_inner(args):
    import bpy
    import bmesh
    from mathutils import Vector

    job = json.loads(Path(args.job_json).read_text(encoding="utf-8-sig"))
    spec = job["spec"]
    prof = job["profile"]
    out_dir = Path(job["out_dir"])
    res_max = int(job["res"])
    palette_rgb = job["palette_rgb"]
    wheel_rgb = job["wheel_rgb"]
    style_key = job["style"]
    is_air = (prof.get("vehicle_type") == "air")

    base_coat_cfg = spec.get("base_coat") or {}
    pattern = base_coat_cfg.get("pattern", "auto")
    if pattern == "auto":
        pattern = _auto_pattern_for_style(style_key)

    bpy.ops.wm.open_mainfile(filepath=prof["base_blend"])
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

    scene.view_settings.view_transform = 'Standard'
    scene.render.bake.use_pass_direct = False
    scene.render.bake.use_pass_indirect = False
    scene.render.bake.use_pass_color = True
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False

    main_obj = bpy.data.objects.get(prof["mesh_name"]) or next(o for o in bpy.data.objects if o.type == 'MESH')
    main_obj.hide_render = True
    mn = Vector(prof["bbox"]["min"])
    mx = Vector(prof["bbox"]["max"])
    sz = Vector(prof["bbox"]["size"])
    center = Vector(prof["bbox"]["center"])
    wheels = prof.get("detected_wheels") or []

    c_pri = _rgb_to_srgb_linear(palette_rgb["primary_base"])
    c_sec = _rgb_to_srgb_linear(palette_rgb["secondary_panel"])
    c_drk = _rgb_to_srgb_linear(palette_rgb["dark_frame"])
    c_acc = _rgb_to_srgb_linear(palette_rgb["accent_stripe"])
    c_trm = _rgb_to_srgb_linear(palette_rgb["trim_highlight"])

    c_rub = _rgb_to_srgb_linear(wheel_rgb["tire_rubber"])
    c_hub = _rgb_to_srgb_linear(wheel_rgb["hub_body"])
    c_lip = _rgb_to_srgb_linear(wheel_rgb["hub_outer_lip"])
    c_cap = _rgb_to_srgb_linear(wheel_rgb["hub_bolt_cap"])

    def _slot_size(slots_list, cap_w):
        for si in slots_list:
            m = main_obj.material_slots[si].material if si < len(main_obj.material_slots) else None
            if m and m.use_nodes:
                for n in m.node_tree.nodes:
                    if n.type == 'TEX_IMAGE' and n.image and n.image.size[0] > 0 and n.image.size[1] > 0:
                        w0, h0 = n.image.size[0], n.image.size[1]
                        if w0 >= h0 * 1.6:
                            return (cap_w, cap_w // 2)
                        elif h0 >= w0 * 1.6:
                            return (cap_w // 2, cap_w)
                        return (cap_w, cap_w)
        return (cap_w, cap_w)

    def create_submesh(name, mat_set, pred=None):
        dup_mesh = main_obj.data.copy()
        dup_obj = bpy.data.objects.new(name, dup_mesh)
        dup_obj.matrix_world = main_obj.matrix_world.copy()
        bpy.context.collection.objects.link(dup_obj)
        bm = bmesh.new()
        bm.from_mesh(dup_mesh)
        uv_lay = bm.loops.layers.uv.active
        mw_local = main_obj.matrix_world
        m3_local = mw_local.to_3x3()
        to_del = []
        for f in bm.faces:
            if f.material_index not in mat_set:
                to_del.append(f)
                continue
            # Filter degenerate full-UV dummy/sensor quads (tiny 3D area spanning whole [0..1]x[0..1] UV)
            if uv_lay is not None and len(f.loops) >= 3:
                us = [l[uv_lay].uv.x for l in f.loops]
                vs = [l[uv_lay].uv.y for l in f.loops]
                du_uv = max(us) - min(us)
                dv_uv = max(vs) - min(vs)
                if (du_uv > 0.45 and dv_uv > 0.45) or (du_uv * dv_uv > 0.16 and f.calc_area() < 0.25):
                    to_del.append(f)
                    continue
            if pred is not None:
                c_w = mw_local @ f.calc_center_median()
                n_w = (m3_local @ f.normal).normalized()
                if not pred(c_w, n_w):
                    to_del.append(f)
        bmesh.ops.delete(bm, geom=to_del, context='FACES')
        bm.to_mesh(dup_mesh)
        bm.free()
        return dup_obj

    def bake_node(dup_obj, builder, w, h, out_png, margin=12, is_noncolor=False):
        if len(dup_obj.data.polygons) == 0:
            bpy.data.objects.remove(dup_obj, do_unlink=True)
            return False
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
        img.colorspace_settings.name = 'Non-Color' if is_noncolor else 'sRGB'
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

    # ---------------- Shader Node Math Helpers ----------------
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

    def _mix_col(nt, fac, col_a, col_b):
        n = nt.nodes.new('ShaderNodeMix')
        n.data_type = 'RGBA'
        n.clamp_factor = True
        if isinstance(fac, (int, float)):
            n.inputs['Factor'].default_value = float(fac)
        else:
            nt.links.new(fac, n.inputs['Factor'])
        if isinstance(col_a, tuple):
            n.inputs['A'].default_value = col_a
        else:
            nt.links.new(col_a, n.inputs['A'])
        if isinstance(col_b, tuple):
            n.inputs['B'].default_value = col_b
        else:
            nt.links.new(col_b, n.inputs['B'])
        return n.outputs['Result']

    def _build_wheel_rmin(nt, sep_pos):
        """Builds exact 3D cylindrical axle distance r_min = min_i(sqrt((X-Xc_i)^2 + (Z-Zc_i)^2))."""
        if not wheels:
            return None, None
        r_min = None
        r_tire_avg = sum(w["r_tire"] for w in wheels) / len(wheels)
        for w in wheels:
            dx = _math(nt, 'SUBTRACT', sep_pos.outputs['X'], w["xc"])
            dz = _math(nt, 'SUBTRACT', sep_pos.outputs['Z'], w["zc"])
            d2 = _math(nt, 'ADD', _math(nt, 'MULTIPLY', dx, dx), _math(nt, 'MULTIPLY', dz, dz))
            r_i = _math(nt, 'SQRT', d2)
            r_min = r_i if r_min is None else _math(nt, 'MINIMUM', r_min, r_i)
        # Gate to outer wheel track band (|Y| > 0.45 * half_width) so inner hull belly isn't touched
        abs_y = _math(nt, 'ABSOLUTE', sep_pos.outputs['Y'])
        y_gate_cfg = base_coat_cfg.get("wheel_y_gate")
        if isinstance(y_gate_cfg, (list, tuple)) and len(y_gate_cfg) == 2:
            y_gate = _map_range(nt, abs_y, float(y_gate_cfg[0]), float(y_gate_cfg[1]), 0.0, 1.0)
        else:
            y_gate = _map_range(nt, abs_y, max(0.35, sz.y * 0.24), max(0.45, sz.y * 0.28), 0.0, 1.0)
        if base_coat_cfg.get("wheel_outer_only", False):
            # Paint the wheel ring only on faces pointing outward on their own side
            # (prevents the far-side inner wheel face showing a stray offset ring in side views).
            _g = nt.nodes.new('ShaderNodeNewGeometry')
            _sn = nt.nodes.new('ShaderNodeSeparateXYZ')
            nt.links.new(_g.outputs['Normal'], _sn.inputs['Vector'])
            _dot = _math(nt, 'MULTIPLY', sep_pos.outputs['Y'], _sn.outputs['Y'])
            _ok = _math(nt, 'GREATER_THAN', _dot, 0.0)
            y_gate = _math(nt, 'MULTIPLY', y_gate, _ok)
        return r_min, (r_tire_avg, y_gate)

    def _build_digital_pixel_masks(nt, pos_out, cell_macro=0.46, cell_micro=0.17):
        """Seamless 3D multi-scale orthogonal digital pixel camouflage (inspired by B5 Leopard 2A4 Piksel, D2 Su-33, D4 Su-57)."""
        def _grid_rand(scale):
            sn = nt.nodes.new('ShaderNodeVectorMath')
            sn.operation = 'SNAP'
            nt.links.new(pos_out, sn.inputs[0])
            sn.inputs[1].default_value = (scale, scale, scale)
            wn = nt.nodes.new('ShaderNodeTexWhiteNoise')
            wn.noise_dimensions = '3D'
            nt.links.new(sn.outputs['Vector'], wn.inputs['Vector'])
            return wn.outputs['Value']
        r_big = _grid_rand(cell_macro)
        r_mid = _grid_rand(cell_micro)
        # Blend macro & micro blocks so pixel clusters have organic silhouettes with razor-sharp 90-deg edges
        r_mix = _math(nt, 'ADD', _math(nt, 'MULTIPLY', r_big, 0.68), _math(nt, 'MULTIPLY', r_mid, 0.32))
        m_sec = _map_range(nt, r_mix, 0.48, 0.485, 0.0, 1.0)
        m_drk = _map_range(nt, r_mix, 0.72, 0.725, 0.0, 1.0)
        # Sparse fine contrast pixel highlights
        r_acc = _grid_rand(cell_micro * 0.85)
        m_acc = _math(nt, 'MULTIPLY',
                      _map_range(nt, r_big, 0.35, 0.36, 0.0, 1.0),
                      _map_range(nt, r_acc, 0.89, 0.895, 0.0, 1.0))
        return m_sec, m_drk, m_acc

    def _build_organic_camo_masks(nt, pos_out, scale=1.15):
        """Seamless 3D soft-edge sprayed military camouflage (inspired by B1 Fury, B3 Wittmann, B4 Tiger 131)."""
        ns1 = nt.nodes.new('ShaderNodeTexNoise')
        ns1.noise_dimensions = '3D'
        ns1.inputs['Scale'].default_value = float(scale)
        ns1.inputs['Detail'].default_value = 3.5
        ns1.inputs['Roughness'].default_value = 0.52
        nt.links.new(pos_out, ns1.inputs['Vector'])

        ns2 = nt.nodes.new('ShaderNodeTexNoise')
        ns2.noise_dimensions = '3D'
        ns2.inputs['Scale'].default_value = float(scale * 1.45)
        ns2.inputs['Detail'].default_value = 2.5
        ns2.inputs['Roughness'].default_value = 0.48
        # Offset vector so second stripe band is independent
        shf = nt.nodes.new('ShaderNodeVectorMath')
        shf.operation = 'ADD'
        nt.links.new(pos_out, shf.inputs[0])
        shf.inputs[1].default_value = (13.7, -7.3, 5.1)
        nt.links.new(shf.outputs['Vector'], ns2.inputs['Vector'])

        m_sec = _map_range(nt, ns1.outputs['Fac'], 0.48, 0.57, 0.0, 1.0, interp='SMOOTHSTEP')
        m_drk = _map_range(nt, ns2.outputs['Fac'], 0.62, 0.71, 0.0, 1.0, interp='SMOOTHSTEP')
        m_acc = _map_range(nt, ns1.outputs['Fac'], 0.99, 1.0, 0.0, 0.0)
        return m_sec, m_drk, m_acc

    def _build_mecha_hex_mask(nt, u_coord, v_coord, freq=14.0):
        """Crisp procedural regular hexagonal honeycomb cells with clean dark seams (inspired by #1 D1 F-4 MECHA2077)."""
        def _hex_sub(u_in, v_in):
            fu = _math(nt, 'SUBTRACT', _math(nt, 'FRACT', u_in), 0.5)
            fv = _math(nt, 'SUBTRACT', _math(nt, 'FRACT', v_in), 0.5)
            au = _math(nt, 'ABSOLUTE', fu)
            av = _math(nt, 'ABSOLUTE', fv)
            # True non-overlapping staggered hexagon cells: center-to-center distance = 0.5, so inner radius 0.21 leaves crisp dark channel
            d_hex = _math(nt, 'MAXIMUM', au, _math(nt, 'ADD', _math(nt, 'MULTIPLY', au, 0.5), _math(nt, 'MULTIPLY', av, 0.866)))
            return _map_range(nt, d_hex, 0.205, 0.225, 1.0, 0.0)
        su = _math(nt, 'MULTIPLY', u_coord, freq)
        sv = _math(nt, 'MULTIPLY', v_coord, freq * 0.57735)
        h1 = _hex_sub(su, sv)
        h2 = _hex_sub(_math(nt, 'ADD', su, 0.5), _math(nt, 'ADD', sv, 0.5))
        return _math(nt, 'MAXIMUM', h1, h2)

    def _build_panel_grid_rand(nt, pos_out, cell=(0.68, 0.56, 0.56)):
        """Quantized 3D skin panel tone modulator (inspired by D5 8K Sabre bare aluminum panels)."""
        sn = nt.nodes.new('ShaderNodeVectorMath')
        sn.operation = 'SNAP'
        nt.links.new(pos_out, sn.inputs[0])
        sn.inputs[1].default_value = cell
        wn = nt.nodes.new('ShaderNodeTexWhiteNoise')
        wn.noise_dimensions = '3D'
        nt.links.new(sn.outputs['Vector'], wn.inputs['Vector'])
        return wn.outputs['Value']

    def _build_base_shader(nt, part_role, mode="color"):
        """
        Pixel-exact procedural base coat & zone mask builder (ShaderNodeNewGeometry.Position/Normal).
        mode='color' -> sRGB armor base coat (+ radial wheels for ground body)
        mode='zones' -> RGB(R=accent_mask, G=dark_mask, B=metal_mask)
        mode='phys'  -> RGB(R=rubber_mask, G=hub_mask, B=chrome_lip_mask)
        """
        geo = nt.nodes.new('ShaderNodeNewGeometry')
        sep_p = nt.nodes.new('ShaderNodeSeparateXYZ')
        sep_n = nt.nodes.new('ShaderNodeSeparateXYZ')
        nt.links.new(geo.outputs['Position'], sep_p.inputs['Vector'])
        nt.links.new(geo.outputs['Normal'], sep_n.inputs['Vector'])

        # Normalized coordinates u_x in [0..1] (rear->front), u_y in [-1..1], u_z in [0..1] (bottom->top)
        nx = _map_range(nt, sep_p.outputs['X'], mn.x, mx.x, 0.0, 1.0)
        ny = _map_range(nt, sep_p.outputs['Y'], mn.y, mx.y, -1.0, 1.0)
        nz = _map_range(nt, sep_p.outputs['Z'], mn.z, mx.z, 0.0, 1.0)
        abs_ny = _math(nt, 'ABSOLUTE', ny)

        # Compute pattern masks: m_sec, m_drk, m_acc, m_met
        if part_role == "gun":
            if pattern in ("ceremonial_livery", "obsidian_ceremonial", "baroque_silver_livery"):
                # Ceremonial barrel: porcelain base + royal navy bore evacuator + twin champagne-gold rings + silver muzzle
                m_sec = _math(nt, 'MULTIPLY',
                              _map_range(nt, nx, 0.675, 0.682, 0.0, 1.0),
                              _map_range(nt, nx, 0.775, 0.782, 1.0, 0.0))
                m_drk = _map_range(nt, nx, 0.610, 0.618, 1.0, 0.0)
                g_ring1 = _math(nt, 'MULTIPLY',
                                _map_range(nt, nx, 0.665, 0.669, 0.0, 1.0),
                                _map_range(nt, nx, 0.673, 0.677, 1.0, 0.0))
                g_ring2 = _math(nt, 'MULTIPLY',
                                _map_range(nt, nx, 0.782, 0.786, 0.0, 1.0),
                                _map_range(nt, nx, 0.790, 0.794, 1.0, 0.0))
                g_ring3 = _math(nt, 'MULTIPLY',
                                _map_range(nt, nx, 0.942, 0.946, 0.0, 1.0),
                                _map_range(nt, nx, 0.952, 0.956, 1.0, 0.0))
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, nx, 0.796, 0.800, 0.0, 1.0),
                              _map_range(nt, nx, 0.808, 0.812, 1.0, 0.0))
                m_met = _math(nt, 'MAXIMUM', _math(nt, 'MAXIMUM', g_ring1, g_ring2), g_ring3)
            elif pattern in ("digital_pixel_camo", "organic_camo"):
                # Historical/tactical barrel: segmented camo bands along barrel (inspired by B3/B4/B5)
                b_seg = _math(nt, 'FRACT', _math(nt, 'MULTIPLY', nx, 5.5))
                m_sec = _map_range(nt, b_seg, 0.45, 0.50, 0.0, 1.0)
                m_drk = _map_range(nt, nx, 0.95, 0.98, 0.0, 1.0)  # muzzle soot tip
                m_acc = _map_range(nt, nx, 0.99, 1.0, 0.0, 0.0)
                m_met = _map_range(nt, nx, 0.96, 0.98, 0.0, 0.5)
            else:
                # Sleek two-tone gun barrel: dark base + primary mid-band + metallic muzzle tip
                m_drk = _map_range(nt, nx, 0.65, 0.67, 1.0, 0.0)
                m_sec = _map_range(nt, nx, 0.72, 0.74, 0.0, 1.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, nx, 0.70, 0.71, 0.0, 1.0),
                              _map_range(nt, nx, 0.73, 0.74, 1.0, 0.0))
                m_met = _map_range(nt, nx, 0.88, 0.90, 0.0, 1.0)
        elif is_air:
            # Aircraft base coat: radome nose dark, subtle wing/spine split + accent leading/spine pinstripe
            radome_cut = 0.86
            m_drk = _map_range(nt, nx, radome_cut - 0.008, radome_cut + 0.008, 0.0, 1.0)
            m_met = _map_range(nt, nx, 0.08, 0.10, 1.0, 0.0)  # rear nozzle metal
            if pattern == "racing_stripe":
                m_sec = _map_range(nt, abs_ny, 0.14, 0.15, 1.0, 0.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, abs_ny, 0.15, 0.16, 0.0, 1.0),
                              _map_range(nt, abs_ny, 0.18, 0.19, 1.0, 0.0))
            elif pattern == "digital_pixel_camo":
                # Modern Russian/NATO digital pixel jet camo (inspired by D2 Su-33 Blue509 & D4 MiG-21S Su-57)
                px_sec, px_drk, px_acc = _build_digital_pixel_masks(nt, geo.outputs['Position'], cell_macro=0.62, cell_micro=0.22)
                # Keep bottom belly cleaner light/secondary tone like real air-superiority fighters
                top_gate = _map_range(nt, sep_n.outputs['Z'], -0.15, 0.15, 0.25, 1.0)
                m_sec = _math(nt, 'MULTIPLY', px_sec, top_gate)
                m_drk = _math(nt, 'MAXIMUM', m_drk, _math(nt, 'MULTIPLY', px_drk, top_gate))
                m_acc = px_acc
            elif pattern == "organic_camo":
                oc_sec, oc_drk, oc_acc = _build_organic_camo_masks(nt, geo.outputs['Position'], scale=0.55)
                top_gate = _map_range(nt, sep_n.outputs['Z'], -0.20, 0.10, 0.0, 1.0)
                m_sec = _math(nt, 'MULTIPLY', oc_sec, top_gate)
                m_drk = _math(nt, 'MAXIMUM', m_drk, _math(nt, 'MULTIPLY', oc_drk, top_gate))
                m_acc = oc_acc
            elif pattern == "mecha_hex_livery":
                # Cyber-mecha matte charcoal + high-metallic hexagonal honeycomb clusters (inspired by #1 D1 F-4 MECHA2077)
                hex_g = _build_mecha_hex_mask(nt, sep_p.outputs['X'], sep_p.outputs['Y'], freq=5.5)
                # Cluster hexes cleanly on wing outer panels, spine shoulders & nose flanks
                c_wing = _math(nt, 'MULTIPLY',
                               _map_range(nt, abs_ny, 0.42, 0.48, 0.0, 1.0),
                               _map_range(nt, abs_ny, 0.86, 0.90, 1.0, 0.0))
                c_spine = _math(nt, 'MULTIPLY',
                                _map_range(nt, nx, 0.44, 0.48, 0.0, 1.0),
                                _map_range(nt, nx, 0.76, 0.80, 1.0, 0.0))
                c_zone = _math(nt, 'MAXIMUM', c_wing, _math(nt, 'MULTIPLY', c_spine, _map_range(nt, abs_ny, 0.18, 0.22, 1.0, 0.0)))
                hex_vis = _math(nt, 'MULTIPLY', hex_g, c_zone)
                diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.9), _math(nt, 'MULTIPLY', abs_ny, 0.7))
                m_sec = _map_range(nt, _math(nt, 'FRACT', diag), 0.58, 0.60, 0.0, 1.0)
                m_acc = hex_vis
                m_met = _math(nt, 'MAXIMUM', m_met, hex_vis)
            elif pattern == "bare_metal_paneled":
                # Bare natural aluminum with per-panel tonal variation + matte-black nose tulip & high-vis wingtips (D5 Sabre)
                pr = _build_panel_grid_rand(nt, geo.outputs['Position'], cell=(0.95, 0.72, 0.72))
                m_sec = _map_range(nt, pr, 0.25, 0.75, 0.0, 0.35)
                # Matte-black nose anti-glare & tulip pattern
                m_drk = _math(nt, 'MAXIMUM',
                              _map_range(nt, nx, 0.87, 0.88, 0.0, 1.0),
                              _math(nt, 'MULTIPLY', _map_range(nt, nx, 0.68, 0.70, 0.0, 1.0),
                                    _math(nt, 'MULTIPLY', _map_range(nt, abs_ny, 0.08, 0.10, 1.0, 0.0),
                                          _map_range(nt, sep_n.outputs['Z'], 0.35, 0.50, 0.0, 1.0))))
                # High-vis painted dielectric wingtip & tail bands
                m_acc = _math(nt, 'MAXIMUM',
                              _map_range(nt, abs_ny, 0.86, 0.88, 0.0, 1.0),
                              _math(nt, 'MULTIPLY', _map_range(nt, nx, 0.18, 0.19, 0.0, 1.0),
                                    _map_range(nt, nx, 0.23, 0.24, 1.0, 0.0)))
            elif pattern == "splinter_camo":
                v1 = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 1.6), _math(nt, 'MULTIPLY', abs_ny, 1.1))
                f1 = _math(nt, 'FRACT', v1)
                m_sec = _map_range(nt, f1, 0.45, 0.47, 0.0, 1.0)
                v2 = _math(nt, 'SUBTRACT', _math(nt, 'MULTIPLY', nx, 1.2), _math(nt, 'MULTIPLY', abs_ny, 1.8))
                f2 = _math(nt, 'FRACT', v2)
                m_drk = _math(nt, 'MAXIMUM', m_drk, _map_range(nt, f2, 0.76, 0.78, 0.0, 1.0))
                m_acc = _map_range(nt, f1, 0.94, 0.96, 0.0, 1.0)
            elif pattern == "ceremonial_livery":
                # Air ceremonial livery: porcelain dorsal wing/fuselage + royal diagonal leading/tail sweep + accent pinstripe
                diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.72), _math(nt, 'MULTIPLY', abs_ny, 0.85))
                m_sec = _map_range(nt, diag, 0.78, 0.80, 0.0, 1.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, diag, 0.74, 0.75, 0.0, 1.0),
                              _map_range(nt, diag, 0.77, 0.78, 1.0, 0.0))
            elif pattern == "dual_lr_split":
                abs_y_m = _math(nt, 'ABSOLUTE', sep_p.outputs['Y'])
                m_sec = _map_range(nt, sep_p.outputs['Y'], -0.02, 0.02, 1.0, 0.0)
                m_acc = _map_range(nt, abs_y_m, 0.03, 0.05, 1.0, 0.0)
            elif pattern == "air_gradient_livery":
                # Smooth multi-tone airframe gradient + symmetric ink-mist flow + subtle panel modulation
                # Eliminates harsh razor-sharp color cuts and flat blank belly/fuselage expanses.
                abs_pos = nt.nodes.new('ShaderNodeCombineXYZ')
                nt.links.new(sep_p.outputs['X'], abs_pos.inputs['X'])
                nt.links.new(_math(nt, 'ABSOLUTE', sep_p.outputs['Y']), abs_pos.inputs['Y'])
                nt.links.new(sep_p.outputs['Z'], abs_pos.inputs['Z'])

                n_mist = nt.nodes.new('ShaderNodeTexNoise')
                n_mist.inputs['Scale'].default_value = 0.20
                n_mist.inputs['Detail'].default_value = 4.0
                n_mist.inputs['Roughness'].default_value = 0.56
                nt.links.new(abs_pos.outputs['Vector'], n_mist.inputs['Vector'])

                n_fine = nt.nodes.new('ShaderNodeTexNoise')
                n_fine.inputs['Scale'].default_value = 0.55
                n_fine.inputs['Detail'].default_value = 3.0
                n_fine.inputs['Roughness'].default_value = 0.50
                nt.links.new(abs_pos.outputs['Vector'], n_fine.inputs['Vector'])

                # Organic flowing longitudinal + spanwise coordinate (softly warped by symmetric 3D mist)
                mist_shift = _math(nt, 'MULTIPLY', _math(nt, 'SUBTRACT', n_mist.outputs['Fac'], 0.5), 0.30)
                flow = _math(nt, 'ADD',
                             _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.52), _math(nt, 'MULTIPLY', abs_ny, 0.48)),
                             mist_shift)

                # Wide, gentle primary -> secondary transition across fuselage, wings & tail (no razor cut)
                grad_main = _map_range(nt, flow, 0.24, 0.86, 0.0, 0.92, clamp=True, interp='SMOOTHSTEP')
                # Belly & lower intake shading gradient + subtle per-panel tonal richness (no flat white belly)
                belly_grad = _map_range(nt, sep_n.outputs['Z'], -0.85, 0.30, 0.62, 0.0, clamp=True, interp='SMOOTHSTEP')
                rear_fade = _map_range(nt, nx, 0.08, 0.44, 0.42, 0.0, clamp=True, interp='SMOOTHSTEP')
                pr = _build_panel_grid_rand(nt, abs_pos.outputs['Vector'], cell=(1.35, 0.95, 0.95))
                panel_mod = _map_range(nt, pr, 0.15, 0.85, 0.0, 0.18, clamp=True)
                mist_veil = _map_range(nt, n_fine.outputs['Fac'], 0.32, 0.72, 0.0, 0.22, clamp=True, interp='SMOOTHSTEP')

                m_sec = _math(nt, 'MAXIMUM', grad_main,
                              _math(nt, 'MAXIMUM', belly_grad,
                                    _math(nt, 'ADD', rear_fade, _math(nt, 'ADD', panel_mod, mist_veil), clamp=True)))

                # Soft feathered radome & wingtip dark-indigo anchor (replaces abrupt hard radome cut)
                nose_soft = _map_range(nt, nx, 0.74, 0.96, 0.0, 0.82, clamp=True, interp='SMOOTHSTEP')
                tip_soft = _map_range(nt, abs_ny, 0.72, 0.98, 0.0, 0.45, clamp=True, interp='SMOOTHSTEP')
                m_drk = _math(nt, 'MAXIMUM', nose_soft, tip_soft)

                # Soft atmospheric accent mist ribbon along flow mid-band & tail/wing edges (max 0.55 opacity)
                band_lo = _map_range(nt, flow, 0.42, 0.56, 0.0, 1.0, clamp=True, interp='SMOOTHSTEP')
                band_hi = _map_range(nt, flow, 0.58, 0.74, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP')
                ribbon = _math(nt, 'MULTIPLY', band_lo, band_hi)
                ribbon_mod = _math(nt, 'MULTIPLY', ribbon, _map_range(nt, n_mist.outputs['Fac'], 0.25, 0.78, 0.22, 0.55, clamp=True))
                tail_glow = _math(nt, 'MULTIPLY',
                                  _map_range(nt, nx, 0.14, 0.34, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP'),
                                  _map_range(nt, nz, 0.52, 0.88, 0.0, 0.38, clamp=True, interp='SMOOTHSTEP'))
                m_acc = _math(nt, 'MAXIMUM', ribbon_mod, tail_glow)
            elif pattern == "air_ceremonial_noir":
                # High-detail dark ceremonial / tailored-noir aircraft livery:
                # Deep obsidian-navy primary + midnight steel-blue ink-mist & rain-streak modulation +
                # smooth feathered radome + flowing LERX/wingtip/tail-crown accent glow + metallic gold pinstripes.
                abs_pos = nt.nodes.new('ShaderNodeCombineXYZ')
                nt.links.new(sep_p.outputs['X'], abs_pos.inputs['X'])
                nt.links.new(_math(nt, 'ABSOLUTE', sep_p.outputs['Y']), abs_pos.inputs['Y'])
                nt.links.new(sep_p.outputs['Z'], abs_pos.inputs['Z'])

                n_mist = nt.nodes.new('ShaderNodeTexNoise')
                n_mist.inputs['Scale'].default_value = 0.24
                n_mist.inputs['Detail'].default_value = 4.0
                n_mist.inputs['Roughness'].default_value = 0.55
                nt.links.new(abs_pos.outputs['Vector'], n_mist.inputs['Vector'])

                # Subtle diagonal "Silent Drizzle" rain-streak micro-texture (3D symmetric, low contrast)
                rain_u = _math(nt, 'ADD', _math(nt, 'MULTIPLY', sep_p.outputs['X'], 2.6),
                               _math(nt, 'MULTIPLY', _math(nt, 'ABSOLUTE', sep_p.outputs['Y']), 4.2))
                rain_w = _math(nt, 'FRACT', _math(nt, 'ADD', rain_u, _math(nt, 'MULTIPLY', n_mist.outputs['Fac'], 0.35)))
                rain_line = _math(nt, 'MULTIPLY',
                                  _map_range(nt, rain_w, 0.02, 0.06, 0.0, 1.0, clamp=True),
                                  _map_range(nt, rain_w, 0.06, 0.14, 1.0, 0.0, clamp=True))
                rain_gate = _map_range(nt, n_mist.outputs['Fac'], 0.35, 0.72, 0.0, 0.28, clamp=True, interp='SMOOTHSTEP')
                rain_veil = _math(nt, 'MULTIPLY', rain_line, rain_gate)

                # Flowing organic secondary midnight-steel panels across upper wings, LERX shoulders & intakes
                mist_shift = _math(nt, 'MULTIPLY', _math(nt, 'SUBTRACT', n_mist.outputs['Fac'], 0.5), 0.22)
                sweep = _math(nt, 'ADD',
                              _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.56), _math(nt, 'MULTIPLY', abs_ny, 0.62)),
                              mist_shift)
                sec_flow = _map_range(nt, sweep, 0.34, 0.78, 0.0, 0.85, clamp=True, interp='SMOOTHSTEP')
                pr = _build_panel_grid_rand(nt, abs_pos.outputs['Vector'], cell=(2.40, 1.65, 1.65))
                panel_mod = _map_range(nt, pr, 0.20, 0.80, 0.0, 0.08, clamp=True)
                # Subtle shoulder lift along mid fuselage & upper engine nacelles
                shoulder_lift = _math(nt, 'MULTIPLY',
                                      _map_range(nt, abs_ny, 0.06, 0.24, 0.0, 0.55, clamp=True, interp='SMOOTHSTEP'),
                                      _map_range(nt, abs_ny, 0.26, 0.44, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP'))
                m_sec = _math(nt, 'MAXIMUM', sec_flow,
                              _math(nt, 'ADD', shoulder_lift, _math(nt, 'ADD', panel_mod, rain_veil), clamp=True))

                # Smooth feathered dark obsidian radome & spine/belly shadow anchors (no hard cut)
                nose_soft = _map_range(nt, nx, 0.77, 0.95, 0.0, 0.88, clamp=True, interp='SMOOTHSTEP')
                belly_center = _math(nt, 'MULTIPLY',
                                     _map_range(nt, sep_n.outputs['Z'], -0.65, -0.15, 0.65, 0.0, clamp=True, interp='SMOOTHSTEP'),
                                     _map_range(nt, abs_ny, 0.0, 0.26, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP'))
                m_drk = _math(nt, 'MAXIMUM', nose_soft, belly_center)

                # Electric accent glow: (1) LERX-to-wing sweeping ribbon, (2) wingtip & stabilator tip gradient,
                # (3) vertical tail top diagonal crown, (4) belly nacelle trim rails
                lerx_diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.58), _math(nt, 'MULTIPLY', abs_ny, 0.78))
                lerx_ribbon = _math(nt, 'MULTIPLY',
                                    _map_range(nt, lerx_diag, 0.65, 0.70, 0.0, 1.0, clamp=True, interp='SMOOTHSTEP'),
                                    _map_range(nt, lerx_diag, 0.72, 0.79, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP'))
                lerx_ribbon = _math(nt, 'MULTIPLY', lerx_ribbon,
                                    _map_range(nt, nx, 0.20, 0.82, 0.92, 0.28, clamp=True))

                # Wingtip & outer trailing edge blue-flame sweep
                tip_grad = _math(nt, 'MULTIPLY',
                                 _map_range(nt, abs_ny, 0.80, 0.97, 0.0, 0.95, clamp=True, interp='SMOOTHSTEP'),
                                 _map_range(nt, nx, 0.16, 0.66, 0.96, 0.40, clamp=True))
                # Stabilator outer corner accent sweep (rear horizontal tails: nx in 0.06..0.28, abs_ny in 0.42..0.62, nz < 0.48)
                stab_tip = _math(nt, 'MULTIPLY',
                                 _math(nt, 'MULTIPLY',
                                       _map_range(nt, nx, 0.07, 0.26, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP'),
                                       _map_range(nt, nz, 0.42, 0.52, 1.0, 0.0, clamp=True)),
                                 _map_range(nt, abs_ny, 0.44, 0.60, 0.0, 0.86, clamp=True, interp='SMOOTHSTEP'))

                # Vertical tail diagonal crown (upper fin tips: nx < 0.36, nz > 0.72)
                tail_diag = _math(nt, 'SUBTRACT', nz, _math(nt, 'MULTIPLY', nx, 0.42))
                tail_crown = _math(nt, 'MULTIPLY',
                                   _map_range(nt, tail_diag, 0.64, 0.73, 0.0, 0.94, clamp=True, interp='SMOOTHSTEP'),
                                   _map_range(nt, nx, 0.34, 0.42, 1.0, 0.0, clamp=True))

                # Belly sleek twin longitudinal flame lines flanking engine nacelles
                belly_rail = _math(nt, 'MULTIPLY',
                                   _map_range(nt, sep_n.outputs['Z'], -0.55, -0.15, 0.88, 0.0, clamp=True),
                                   _math(nt, 'MULTIPLY',
                                         _map_range(nt, abs_ny, 0.242, 0.252, 0.0, 1.0, clamp=True),
                                         _map_range(nt, abs_ny, 0.264, 0.274, 1.0, 0.0, clamp=True)))
                belly_rail = _math(nt, 'MULTIPLY', belly_rail,
                                   _math(nt, 'MULTIPLY',
                                         _map_range(nt, nx, 0.14, 0.22, 0.0, 1.0, clamp=True),
                                         _map_range(nt, nx, 0.66, 0.74, 1.0, 0.0, clamp=True)))

                m_acc = _math(nt, 'MAXIMUM', lerx_ribbon,
                              _math(nt, 'MAXIMUM', tip_grad,
                                    _math(nt, 'MAXIMUM', stab_tip, _math(nt, 'MAXIMUM', tail_crown, belly_rail))))

                # Crisp Razor-Thin Metallic Amber-Gold Ceremonial Pinstripes (3-5cm precision lines)
                # 1) Fine gold hairline hugging the LERX-to-wing sweep
                g_lerx = _math(nt, 'MULTIPLY',
                               _map_range(nt, lerx_diag, 0.634, 0.637, 0.0, 1.0, clamp=True),
                               _map_range(nt, lerx_diag, 0.639, 0.642, 1.0, 0.0, clamp=True))
                g_lerx = _math(nt, 'MULTIPLY', g_lerx,
                               _math(nt, 'MULTIPLY',
                                     _map_range(nt, nx, 0.18, 0.23, 0.0, 1.0, clamp=True),
                                     _map_range(nt, nx, 0.78, 0.83, 1.0, 0.0, clamp=True)))
                # 2) Crisp narrow gold wingtip cut line
                g_tip = _math(nt, 'MULTIPLY',
                              _map_range(nt, abs_ny, 0.788, 0.791, 0.0, 1.0, clamp=True),
                              _map_range(nt, abs_ny, 0.793, 0.796, 1.0, 0.0, clamp=True))
                g_tip = _math(nt, 'MULTIPLY', g_tip, _map_range(nt, nx, 0.24, 0.62, 1.0, 0.0, clamp=True))
                # 3) Crisp narrow gold diagonal fin-crown trim line
                g_tail = _math(nt, 'MULTIPLY',
                               _math(nt, 'MULTIPLY',
                                     _map_range(nt, tail_diag, 0.620, 0.624, 0.0, 1.0, clamp=True),
                                     _map_range(nt, tail_diag, 0.626, 0.630, 1.0, 0.0, clamp=True)),
                               _map_range(nt, nx, 0.34, 0.42, 1.0, 0.0, clamp=True))
                # 4) Nose-to-intake sleek flank gold trim line
                g_flank = _math(nt, 'MULTIPLY',
                                _math(nt, 'MULTIPLY',
                                      _map_range(nt, nz, 0.350, 0.353, 0.0, 1.0, clamp=True),
                                      _map_range(nt, nz, 0.355, 0.358, 1.0, 0.0, clamp=True)),
                                _math(nt, 'MULTIPLY',
                                      _map_range(nt, nx, 0.42, 0.48, 0.0, 1.0, clamp=True),
                                      _map_range(nt, nx, 0.79, 0.83, 1.0, 0.0, clamp=True)))
                # 5) Belly twin gold inner hairline accompanying belly flame rail
                g_belly = _math(nt, 'MULTIPLY',
                                _map_range(nt, sep_n.outputs['Z'], -0.55, -0.15, 0.95, 0.0, clamp=True),
                                _math(nt, 'MULTIPLY',
                                      _map_range(nt, abs_ny, 0.228, 0.231, 0.0, 1.0, clamp=True),
                                      _map_range(nt, abs_ny, 0.233, 0.236, 1.0, 0.0, clamp=True)))
                g_belly = _math(nt, 'MULTIPLY', g_belly,
                                _math(nt, 'MULTIPLY',
                                      _map_range(nt, nx, 0.14, 0.22, 0.0, 1.0, clamp=True),
                                      _map_range(nt, nx, 0.66, 0.74, 1.0, 0.0, clamp=True)))
                m_met = _math(nt, 'MAXIMUM', g_lerx,
                              _math(nt, 'MAXIMUM', g_tip,
                                    _math(nt, 'MAXIMUM', g_tail, _math(nt, 'MAXIMUM', g_flank, g_belly))))
            elif pattern == "air_smooth_gradient":
                # Seamless multi-zone 3D smooth gradient aircraft livery (zero hard paint edges!):
                # Smoothly transitions from light ceramic/silver nose & belly -> rich secondary emerald/slate mid-body & wings
                # -> deep dark obsidian dorsal spine, outer wingtips, feathered radome & upper tailfin.
                abs_pos = nt.nodes.new('ShaderNodeCombineXYZ')
                nt.links.new(sep_p.outputs['X'], abs_pos.inputs['X'])
                nt.links.new(_math(nt, 'ABSOLUTE', sep_p.outputs['Y']), abs_pos.inputs['Y'])
                nt.links.new(sep_p.outputs['Z'], abs_pos.inputs['Z'])

                n_silk = nt.nodes.new('ShaderNodeTexNoise')
                n_silk.inputs['Scale'].default_value = 0.22
                n_silk.inputs['Detail'].default_value = 3.0
                n_silk.inputs['Roughness'].default_value = 0.50
                nt.links.new(abs_pos.outputs['Vector'], n_silk.inputs['Vector'])
                silk_w = _math(nt, 'MULTIPLY', _math(nt, 'SUBTRACT', n_silk.outputs['Fac'], 0.5), 0.08)

                # Smooth upper-surface mask (belly stays crisp light ceramic, upper/sides transition silky-smooth)
                is_upper = _map_range(nt, sep_n.outputs['Z'], -0.35, 0.28, 0.0, 1.0, clamp=True, interp='SMOOTHSTEP')

                # 1) Secondary rich mid-tone flow (e.g. deep emerald-slate):
                #    Fades smoothly from bright nose (nx~0.76) -> rich mid/rear fuselage (nx~0.34)
                #    AND smoothly outward from inner fuselage (abs_ny~0.10) -> mid/outer wings (abs_ny~0.58)
                axial_flow = _map_range(nt, _math(nt, 'ADD', nx, silk_w), 0.78, 0.24, 0.0, 0.92, clamp=True, interp='SMOOTHSTEP')
                span_flow  = _map_range(nt, _math(nt, 'ADD', abs_ny, silk_w), 0.12, 0.62, 0.0, 0.95, clamp=True, interp='SMOOTHSTEP')
                # Upper fuselage & dorsal shoulders get an extra smooth mid-tone wrap so dorsal graphics blend seamlessly
                dorsal_mid = _math(nt, 'MULTIPLY',
                                   _map_range(nt, nx, 0.14, 0.74, 0.90, 0.0, clamp=True, interp='SMOOTHSTEP'),
                                   _map_range(nt, abs_ny, 0.0, 0.26, 1.0, 0.20, clamp=True, interp='SMOOTHSTEP'))
                sec_raw = _math(nt, 'MAXIMUM', _math(nt, 'MAXIMUM', axial_flow, span_flow), dorsal_mid)
                # Keep light belly clean, with only gentle 22% secondary tint along outer underwing
                belly_wing_tint = _math(nt, 'MULTIPLY',
                                        _map_range(nt, sep_n.outputs['Z'], -0.45, 0.05, 0.24, 0.0, clamp=True, interp='SMOOTHSTEP'),
                                        _map_range(nt, abs_ny, 0.35, 0.85, 0.0, 1.0, clamp=True, interp='SMOOTHSTEP'))
                m_sec = _math(nt, 'MAXIMUM', _math(nt, 'MULTIPLY', sec_raw, is_upper), belly_wing_tint)

                # 2) Deep dark obsidian core gradient (zero sharp lines — ultra-smooth feathered transitions):
                #    (a) Soft elliptical dorsal spine dark cradle (merges spine graphics effortlessly into fuselage!)
                spine_x = _math(nt, 'MULTIPLY',
                                _map_range(nt, nx, 0.18, 0.34, 0.0, 1.0, clamp=True, interp='SMOOTHSTEP'),
                                _map_range(nt, nx, 0.56, 0.74, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP'))
                spine_y = _map_range(nt, abs_ny, 0.04, 0.22, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP')
                spine_drk = _math(nt, 'MULTIPLY', _math(nt, 'MULTIPLY', spine_x, spine_y),
                                  _map_range(nt, sep_n.outputs['Z'], 0.05, 0.45, 0.0, 0.92, clamp=True, interp='SMOOTHSTEP'))
                #    (b) Outer wing smooth fade into deep obsidian (abs_ny 0.50 -> 0.90)
                wing_drk = _math(nt, 'MULTIPLY',
                                 _map_range(nt, abs_ny, 0.48, 0.90, 0.0, 0.88, clamp=True, interp='SMOOTHSTEP'),
                                 is_upper)
                #    (c) Tailfin & rear stabilator gentle dark upper gradient
                tail_drk = _math(nt, 'MULTIPLY',
                                 _map_range(nt, nx, 0.05, 0.34, 0.82, 0.0, clamp=True, interp='SMOOTHSTEP'),
                                 _map_range(nt, nz, 0.38, 0.82, 0.18, 0.90, clamp=True, interp='SMOOTHSTEP'))
                #    (d) Smooth feathered radome nose cap (no harsh black band)
                nose_drk = _map_range(nt, nx, 0.85, 0.96, 0.0, 0.92, clamp=True, interp='SMOOTHSTEP')
                m_drk = _math(nt, 'MAXIMUM', spine_drk,
                              _math(nt, 'MAXIMUM', wing_drk, _math(nt, 'MAXIMUM', tail_drk, nose_drk)))

                # 3) Subtle atmospheric accent glow along extreme wingtips & upper tailfin trailing crest
                tip_acc = _math(nt, 'MULTIPLY',
                                _map_range(nt, abs_ny, 0.86, 0.99, 0.0, 0.42, clamp=True, interp='SMOOTHSTEP'),
                                is_upper)
                tail_acc = _math(nt, 'MULTIPLY',
                                 _map_range(nt, nx, 0.08, 0.28, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP'),
                                 _map_range(nt, nz, 0.72, 0.96, 0.0, 0.35, clamp=True, interp='SMOOTHSTEP'))
                m_acc = _math(nt, 'MAXIMUM', tip_acc, tail_acc)
                m_met = _map_range(nt, nz, 0.01, 0.02, 0.0, 0.0)
            elif pattern == "geometric_split":
                diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.85), _math(nt, 'MULTIPLY', abs_ny, 0.75))
                m_sec = _map_range(nt, diag, 0.68, 0.70, 0.0, 1.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, diag, 0.67, 0.68, 0.0, 1.0),
                              _map_range(nt, diag, 0.70, 0.71, 1.0, 0.0))
            elif pattern == "solid_tactical":
                m_sec = _map_range(nt, sep_n.outputs['Z'], -0.15, 0.15, 1.0, 0.0)  # lighter/secondary belly
                m_acc = _map_range(nt, abs_ny, 0.92, 0.94, 0.0, 1.0)
            else:  # clean_split
                m_sec = _map_range(nt, sep_n.outputs['Z'], -0.20, 0.10, 1.0, 0.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, abs_ny, 0.88, 0.90, 0.0, 1.0),
                              _map_range(nt, abs_ny, 0.93, 0.95, 1.0, 0.0))
        else:
            # Ground vehicle base coat (body / turret / addons)
            low_hull_drk = _map_range(nt, nz, 0.22, 0.25, 1.0, 0.0)
            m_met = _map_range(nt, nz, 0.01, 0.02, 0.0, 0.0)
            if pattern == "digital_pixel_camo":
                # True 3D seamless multi-scale digital pixel armor camo (inspired by B5 Leopard 2A4 Piksel)
                m_sec, px_drk, m_acc = _build_digital_pixel_masks(nt, geo.outputs['Position'], cell_macro=0.44, cell_micro=0.16)
                m_drk = _math(nt, 'MAXIMUM', low_hull_drk, px_drk)
            elif pattern == "organic_camo":
                # True 3D soft-edge sprayed two/three-tone military camo (inspired by B1 Fury, B3 Wittmann, B4 Tiger 131)
                m_sec, oc_drk, m_acc = _build_organic_camo_masks(nt, geo.outputs['Position'], scale=1.10)
                m_drk = _math(nt, 'MAXIMUM', low_hull_drk, oc_drk)
            elif pattern == "mecha_hex_livery":
                # Ground cyber-mecha charcoal armor + metallic hex clusters along flanks & turret cheeks
                hex_side = _build_mecha_hex_mask(nt, sep_p.outputs['X'], sep_p.outputs['Z'], freq=6.0)
                hex_top = _build_mecha_hex_mask(nt, sep_p.outputs['X'], sep_p.outputs['Y'], freq=6.0)
                is_top = _map_range(nt, sep_n.outputs['Z'], 0.55, 0.70, 0.0, 1.0)
                hex_g = _math(nt, 'ADD', _math(nt, 'MULTIPLY', hex_top, is_top), _math(nt, 'MULTIPLY', hex_side, _math(nt, 'SUBTRACT', 1.0, is_top)))
                diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.8), _math(nt, 'MULTIPLY', nz, 0.9))
                c_band = _math(nt, 'MULTIPLY', _map_range(nt, diag, 0.45, 0.48, 0.0, 1.0), _map_range(nt, diag, 0.92, 0.96, 1.0, 0.0))
                m_sec = _map_range(nt, diag, 0.72, 0.74, 0.0, 1.0)
                m_drk = low_hull_drk
                m_acc = _math(nt, 'MULTIPLY', hex_g, c_band)
                m_met = m_acc
            elif pattern == "bare_metal_paneled":
                pr = _build_panel_grid_rand(nt, geo.outputs['Position'], cell=(0.62, 0.52, 0.52))
                m_sec = _map_range(nt, pr, 0.25, 0.75, 0.0, 0.35)
                m_drk = low_hull_drk
                m_acc = _math(nt, 'MULTIPLY', _map_range(nt, nz, 0.36, 0.37, 0.0, 1.0), _map_range(nt, nz, 0.39, 0.40, 1.0, 0.0))
            elif pattern == "splinter_camo":
                v1 = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 2.2), _math(nt, 'MULTIPLY', nz, 1.4))
                v1 = _math(nt, 'ADD', v1, _math(nt, 'MULTIPLY', abs_ny, 1.1))
                f1 = _math(nt, 'FRACT', v1)
                v2 = _math(nt, 'SUBTRACT', _math(nt, 'MULTIPLY', nx, 1.7), _math(nt, 'MULTIPLY', abs_ny, 2.1))
                f2 = _math(nt, 'FRACT', v2)
                m_sec = _map_range(nt, f1, 0.44, 0.46, 0.0, 1.0)
                m_drk = _math(nt, 'MAXIMUM', low_hull_drk, _map_range(nt, f2, 0.70, 0.72, 0.0, 1.0))
                m_acc = _map_range(nt, f1, 0.94, 0.96, 0.0, 1.0)
            elif pattern == "racing_stripe":
                m_sec = _map_range(nt, abs_ny, 0.14, 0.155, 1.0, 0.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, abs_ny, 0.155, 0.165, 0.0, 1.0),
                              _map_range(nt, abs_ny, 0.20, 0.21, 1.0, 0.0))
                m_drk = low_hull_drk
            elif pattern == "ceremonial_livery":
                # Ceremonial luxury itasha livery:
                # Porcelain/primary upper hull & turret deck + diagonal swept royal-color lower skirt/cloak +
                # twin parallel azure accent + champagne-gold pinstripe trim along the sweep & skirt hem.
                z_m = sep_p.outputs['Z']
                x_m = sep_p.outputs['X']
                abs_y_m = _math(nt, 'ABSOLUTE', sep_p.outputs['Y'])
                if part_role == "turret":
                    # Swept royal lower-turret cheek & bustle band with twin azure + gold pinstripe
                    sweep_t = _math(nt, 'SUBTRACT', z_m, _math(nt, 'MULTIPLY', x_m, 0.14))
                    m_sec = _map_range(nt, sweep_t, 1.80, 1.83, 1.0, 0.0)
                    # Accent azure band right above the royal sweep
                    m_acc = _math(nt, 'MULTIPLY',
                                  _map_range(nt, sweep_t, 1.830, 1.838, 0.0, 1.0),
                                  _map_range(nt, sweep_t, 1.872, 1.880, 1.0, 0.0))
                    # Twin fine champagne-gold ceremonial lines bracketing the azure stripe
                    g1 = _math(nt, 'MULTIPLY',
                               _map_range(nt, sweep_t, 1.820, 1.825, 0.0, 1.0),
                               _map_range(nt, sweep_t, 1.832, 1.837, 1.0, 0.0))
                    g2 = _math(nt, 'MULTIPLY',
                               _map_range(nt, sweep_t, 1.880, 1.885, 0.0, 1.0),
                               _map_range(nt, sweep_t, 1.892, 1.897, 1.0, 0.0))
                    m_met = _math(nt, 'MAXIMUM', g1, g2)
                    m_drk = _map_range(nt, z_m, 1.56, 1.60, 1.0, 0.0)
                else:
                    # Hull body: crisp porcelain upper deck/UFP + swept royal-navy cloak across side skirts & rear lower hull
                    # Side-skirt/hull sweep line stays cleanly along skirt upper seam (never bleeding onto rear fuel box)
                    sweep_b = _math(nt, 'ADD', z_m, _math(nt, 'MULTIPLY', x_m, 0.020))
                    m_skirt_royal = _map_range(nt, sweep_b, 1.155, 1.170, 1.0, 0.0)
                    # Front nose lower beak royal cap
                    m_nose_royal = _math(nt, 'MULTIPLY',
                                         _map_range(nt, x_m, 2.78, 2.84, 0.0, 1.0),
                                         _map_range(nt, z_m, 1.24, 1.28, 1.0, 0.0))
                    m_sec = _math(nt, 'MAXIMUM', m_skirt_royal, m_nose_royal)

                    # Crisp narrow azure accent pinstripe hugging the porcelain/royal skirt seam
                    acc_upper = _math(nt, 'MULTIPLY',
                                      _map_range(nt, sweep_b, 1.174, 1.180, 0.0, 1.0),
                                      _map_range(nt, sweep_b, 1.202, 1.208, 1.0, 0.0))
                    # Subtle diagonal azure sash on the lower royal skirt only (below z=1.08)
                    sash_u = _math(nt, 'ADD', _math(nt, 'MULTIPLY', x_m, 0.42), _math(nt, 'MULTIPLY', z_m, 0.95))
                    sash_f = _math(nt, 'FRACT', _math(nt, 'MULTIPLY', sash_u, 0.65))
                    acc_skirt = _math(nt, 'MULTIPLY',
                                      _math(nt, 'MULTIPLY',
                                            _map_range(nt, sash_f, 0.12, 0.14, 0.0, 1.0),
                                            _map_range(nt, sash_f, 0.165, 0.185, 1.0, 0.0)),
                                      _math(nt, 'MULTIPLY',
                                            _map_range(nt, z_m, 0.78, 0.82, 0.0, 1.0),
                                            _map_range(nt, z_m, 1.06, 1.10, 1.0, 0.0)))
                    m_acc = _math(nt, 'MAXIMUM', acc_upper, acc_skirt)

                    # Razor-sharp champagne-gold ceremonial piping along sweep seam & skirt hem
                    g_seam = _math(nt, 'MULTIPLY',
                                   _map_range(nt, sweep_b, 1.164, 1.169, 0.0, 1.0),
                                   _map_range(nt, sweep_b, 1.174, 1.179, 1.0, 0.0))
                    g_hem = _math(nt, 'MULTIPLY',
                                  _math(nt, 'MULTIPLY',
                                        _map_range(nt, z_m, 0.865, 0.872, 0.0, 1.0),
                                        _map_range(nt, z_m, 0.886, 0.893, 1.0, 0.0)),
                                  _map_range(nt, abs_y_m, 1.32, 1.38, 0.0, 1.0))
                    m_met = _math(nt, 'MAXIMUM', g_seam, g_hem)

                    # Deep midnight chassis belly & rear grille bed
                    m_drk = _map_range(nt, z_m, 0.62, 0.68, 1.0, 0.0)
            elif pattern == "obsidian_ceremonial":
                # Dark-obsidian luxury ceremonial livery (immune to tall radio antennas via capped armor_z_max):
                # Deep obsidian primary armor (~75%) + crisp angular ice-silver highlights (~20%) + fine crimson/platinum piping.
                z_m = sep_p.outputs['Z']
                x_m = sep_p.outputs['X']
                abs_y_m = _math(nt, 'ABSOLUTE', sep_p.outputs['Y'])
                armor_z_max = min(mx.z, mn.z + 2.75)
                az = _map_range(nt, z_m, mn.z, armor_z_max, 0.0, 1.0)
                if part_role == "turret" or "turret" in part_role:
                    # True deep obsidian turret core + crisp narrow ice-silver outer bevel rails & razor-sharp crimson pinstripe
                    # (No giant pale/pink slabs on the turret roof!)
                    m_edge_sil = _math(nt, 'MULTIPLY',
                                       _map_range(nt, abs_ny, 0.78, 0.81, 0.0, 1.0),
                                       _map_range(nt, az, 0.74, 0.77, 0.0, 1.0))
                    m_lower_sil = _math(nt, 'MULTIPLY',
                                        _map_range(nt, az, 0.660, 0.668, 0.0, 1.0),
                                        _map_range(nt, az, 0.692, 0.700, 1.0, 0.0))
                    m_sec = _math(nt, 'MAXIMUM', m_edge_sil, m_lower_sil)
                    # Razor-sharp crimson pinstripe hugging lower turret seam & outer roof rail
                    acc1 = _math(nt, 'MULTIPLY',
                                 _map_range(nt, az, 0.642, 0.648, 0.0, 1.0),
                                 _map_range(nt, az, 0.656, 0.662, 1.0, 0.0))
                    acc2 = _math(nt, 'MULTIPLY',
                                 _math(nt, 'MULTIPLY',
                                       _map_range(nt, abs_ny, 0.755, 0.766, 0.0, 1.0),
                                       _map_range(nt, abs_ny, 0.774, 0.785, 1.0, 0.0)),
                                 _map_range(nt, az, 0.73, 0.76, 0.0, 1.0))
                    m_acc = _math(nt, 'MAXIMUM', acc1, acc2)
                    m_met = _math(nt, 'MULTIPLY',
                                  _map_range(nt, az, 0.702, 0.708, 0.0, 1.0),
                                  _map_range(nt, az, 0.714, 0.720, 1.0, 0.0))
                    m_drk = _map_range(nt, az, 0.56, 0.60, 1.0, 0.0)
                elif "kate" in part_role or "usmc" in part_role:
                    # Stealth tactical dark obsidian & charcoal stowage/spare-wheel/boxes (ZERO bright white clutter)
                    m_sec = _map_range(nt, az, 2.0, 2.1, 0.0, 1.0)
                    m_acc = _math(nt, 'MULTIPLY',
                                  _map_range(nt, az, 0.855, 0.862, 0.0, 1.0),
                                  _map_range(nt, az, 0.870, 0.877, 1.0, 0.0))
                    m_met = _map_range(nt, az, 2.0, 2.1, 0.0, 1.0)
                    m_drk = _map_range(nt, az, 0.76, 0.84, 1.0, 0.0)
                else:
                    # Hull body & side-skirt add-on armor: deep obsidian base + razor-sharp ice-silver upper fender bevels + crimson/platinum rails
                    m_fender_sil = _math(nt, 'MULTIPLY',
                                         _map_range(nt, abs_ny, 0.85, 0.88, 0.0, 1.0),
                                         _map_range(nt, az, 0.49, 0.52, 0.0, 1.0))
                    diag_b = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.55), _math(nt, 'MULTIPLY', az, 0.75))
                    m_diag_sil = _math(nt, 'MULTIPLY',
                                       _map_range(nt, diag_b, 0.80, 0.812, 0.0, 1.0),
                                       _map_range(nt, diag_b, 0.835, 0.847, 1.0, 0.0))
                    m_sec = _math(nt, 'MAXIMUM', m_fender_sil, m_diag_sil)
                    acc1 = _math(nt, 'MULTIPLY',
                                 _map_range(nt, diag_b, 0.785, 0.793, 0.0, 1.0),
                                 _map_range(nt, diag_b, 0.800, 0.808, 1.0, 0.0))
                    acc2 = _math(nt, 'MULTIPLY',
                                 _map_range(nt, az, 0.470, 0.478, 0.0, 1.0),
                                 _map_range(nt, az, 0.490, 0.498, 1.0, 0.0))
                    m_acc = _math(nt, 'MAXIMUM', acc1, acc2)
                    m_met = _math(nt, 'MULTIPLY',
                                  _math(nt, 'MULTIPLY',
                                        _map_range(nt, az, 0.225, 0.233, 0.0, 1.0),
                                        _map_range(nt, az, 0.244, 0.252, 1.0, 0.0)),
                                  _map_range(nt, abs_ny, 0.78, 0.84, 0.0, 1.0))
                    m_drk = _map_range(nt, az, 0.19, 0.22, 1.0, 0.0)
            elif pattern == "baroque_silver_livery":
                # Bright multi-tone Baroque silver livery (designed for in-game War Thunder daylight clarity):
                # Ice-silver white primary (~50%) + deep indigo-navy swept armor blocks (~25%) +
                # cool mist-silver-blue intermediate panels (~15%) + crimson & champagne-gold twin ceremonial piping (~10%).
                z_m = sep_p.outputs['Z']
                x_m = sep_p.outputs['X']
                abs_y_m = _math(nt, 'ABSOLUTE', sep_p.outputs['Y'])
                armor_z_max = min(mx.z, mn.z + 2.75)
                az = _map_range(nt, z_m, mn.z, armor_z_max, 0.0, 1.0)
                if part_role == "turret" or "turret" in part_role:
                    # Bright ice-silver roof & sides + deep indigo lower turret collar & swept cheek base + mist-blue upper accent blocks
                    sweep_t = _math(nt, 'SUBTRACT', az, _math(nt, 'MULTIPLY', nx, 0.18))
                    m_sec = _map_range(nt, sweep_t, 0.545, 0.560, 1.0, 0.0)
                    # Intermediate mist-silver-blue panel on outer roof rails & rear turret shoulders (rich 3-step tone!)
                    m_drk = _math(nt, 'MULTIPLY',
                                  _map_range(nt, abs_ny, 0.64, 0.68, 0.0, 1.0),
                                  _map_range(nt, az, 0.72, 0.76, 0.0, 1.0))
                    # Crisp crimson accent stripe hugging the white/indigo sweep seam
                    acc1 = _math(nt, 'MULTIPLY',
                                 _map_range(nt, sweep_t, 0.562, 0.569, 0.0, 1.0),
                                 _map_range(nt, sweep_t, 0.584, 0.591, 1.0, 0.0))
                    acc2 = _math(nt, 'MULTIPLY',
                                 _math(nt, 'MULTIPLY',
                                       _map_range(nt, abs_ny, 0.625, 0.635, 0.0, 1.0),
                                       _map_range(nt, abs_ny, 0.642, 0.652, 1.0, 0.0)),
                                 _map_range(nt, az, 0.72, 0.75, 0.0, 1.0))
                    m_acc = _math(nt, 'MAXIMUM', acc1, acc2)
                    # Fine champagne-gold baroque hairline bracketing the crimson stripe
                    g1 = _math(nt, 'MULTIPLY',
                               _map_range(nt, sweep_t, 0.553, 0.558, 0.0, 1.0),
                               _map_range(nt, sweep_t, 0.563, 0.568, 1.0, 0.0))
                    g2 = _math(nt, 'MULTIPLY',
                               _map_range(nt, sweep_t, 0.592, 0.597, 0.0, 1.0),
                               _map_range(nt, sweep_t, 0.602, 0.607, 1.0, 0.0))
                    m_met = _math(nt, 'MAXIMUM', g1, g2)
                elif "kate" in part_role or "usmc" in part_role:
                    # Distinct multi-tone bright stowage: mist-blue boxes + deep indigo racks + ice-silver highlights + crimson straps
                    m_drk = _map_range(nt, az, 0.74, 0.80, 0.0, 1.0)
                    m_sec = _map_range(nt, az, 0.72, 0.76, 1.0, 0.0)
                    m_acc = _math(nt, 'MULTIPLY',
                                  _map_range(nt, az, 0.84, 0.85, 0.0, 1.0),
                                  _map_range(nt, az, 0.868, 0.878, 1.0, 0.0))
                    m_met = _math(nt, 'MULTIPLY',
                                  _map_range(nt, az, 0.88, 0.888, 0.0, 1.0),
                                  _map_range(nt, az, 0.896, 0.904, 1.0, 0.0))
                else:
                    # Hull body & side-skirt armor: bright ice-silver upper hull + deep indigo lower skirt hem & nose bevel +
                    # mist-silver-blue intermediate diagonal panels + crimson & champagne-gold double rails!
                    sweep_b = _math(nt, 'ADD', az, _math(nt, 'MULTIPLY', nx, 0.09))
                    m_low_ind = _map_range(nt, sweep_b, 0.285, 0.300, 1.0, 0.0)
                    m_nose_ind = _math(nt, 'MULTIPLY',
                                       _map_range(nt, nx, 0.78, 0.80, 0.0, 1.0),
                                       _map_range(nt, az, 0.45, 0.48, 1.0, 0.0))
                    m_sec = _math(nt, 'MAXIMUM', m_low_ind, m_nose_ind)
                    # Intermediate cool mist-silver-blue panels along outer top fenders & rear shoulder
                    m_fend_mist = _math(nt, 'MULTIPLY',
                                        _map_range(nt, abs_ny, 0.76, 0.79, 0.0, 1.0),
                                        _map_range(nt, az, 0.46, 0.49, 0.0, 1.0))
                    m_rear_mist = _math(nt, 'MULTIPLY',
                                        _map_range(nt, nx, 0.16, 0.19, 1.0, 0.0),
                                        _map_range(nt, az, 0.32, 0.36, 0.0, 1.0))
                    m_drk = _math(nt, 'MAXIMUM', m_fend_mist, m_rear_mist)
                    # Crisp crimson accent pinstripe along the skirt sweep & upper fender crease
                    acc1 = _math(nt, 'MULTIPLY',
                                 _map_range(nt, sweep_b, 0.304, 0.311, 0.0, 1.0),
                                 _map_range(nt, sweep_b, 0.326, 0.333, 1.0, 0.0))
                    acc2 = _math(nt, 'MULTIPLY',
                                 _math(nt, 'MULTIPLY',
                                       _map_range(nt, abs_ny, 0.742, 0.752, 0.0, 1.0),
                                       _map_range(nt, abs_ny, 0.762, 0.772, 1.0, 0.0)),
                                 _map_range(nt, az, 0.45, 0.48, 0.0, 1.0))
                    m_acc = _math(nt, 'MAXIMUM', acc1, acc2)
                    # Champagne-gold ceremonial piping along skirt seam & lower hem
                    g1 = _math(nt, 'MULTIPLY',
                               _map_range(nt, sweep_b, 0.295, 0.300, 0.0, 1.0),
                               _map_range(nt, sweep_b, 0.305, 0.310, 1.0, 0.0))
                    g2 = _math(nt, 'MULTIPLY',
                               _map_range(nt, az, 0.215, 0.222, 0.0, 1.0),
                               _map_range(nt, az, 0.232, 0.239, 1.0, 0.0))
                    m_met = _math(nt, 'MAXIMUM', g1, g2)
            elif pattern == "dual_lr_split":
                # Ceremonial Left (primary_base / deep navy) vs Right (secondary_panel / ice white) dual-side split
                # with crisp trim_highlight ceremonial centerline divider & dark lower hull/shared roadwheel guard.
                # Center spine gold divider: |Y| <= 0.028m
                abs_y_m = _math(nt, 'ABSOLUTE', sep_p.outputs['Y'])
                m_spine = _map_range(nt, abs_y_m, 0.020, 0.030, 1.0, 0.0)
                # Right side (Y < 0): m_right_half = 1, Left side (Y > 0): 0
                m_right_half = _map_range(nt, sep_p.outputs['Y'], -0.012, 0.012, 1.0, 0.0)
                # Diagonal ceremonial accent stripe on both sides
                diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.70), _math(nt, 'MULTIPLY', nz, 0.65))
                m_diag_line = _math(nt, 'MULTIPLY',
                                    _map_range(nt, diag, 0.638, 0.643, 0.0, 1.0),
                                    _map_range(nt, diag, 0.650, 0.655, 1.0, 0.0))
                m_diag_band = _map_range(nt, diag, 0.642, 0.652, 0.0, 1.0)
                # Keep lower roadwheel/shared skirt zone (Z < 0.88m on ground body) clean dark_frame
                m_low_wheel = _map_range(nt, sep_p.outputs['Z'], mn.z + 0.80, mn.z + 0.86, 1.0, 0.0) if part_role == "body" else _map_range(nt, nz, 0.12, 0.16, 1.0, 0.0)
                m_sec = m_right_half
                m_drk = m_low_wheel
                m_acc = m_diag_line
                m_met = m_spine
            elif pattern == "ground_twin_pop_noir":
                # High-contrast Twin Pop-Art Matte Noir ground livery:
                # Matte obsidian primary (#181A20) + cool slate highlights (#2C313C) +
                # diagonal centerline cyan lightning split (#00E5D4 -> m_met metallic gloss) +
                # Left half magenta/secondary pop slashes vs Right half crimson/accent pop slashes.
                x_m = sep_p.outputs['X']
                y_m = sep_p.outputs['Y']
                z_m = sep_p.outputs['Z']
                abs_y_m = _math(nt, 'ABSOLUTE', y_m)
                armor_z_max = min(mx.z, mn.z + 2.85)
                az = _map_range(nt, z_m, mn.z, armor_z_max, 0.0, 1.0)
                if part_role == "turret" or "turret" in part_role:
                    # Sleek matte obsidian turret with cool slate beveled upper cheeks + crisp cyan trim line
                    m_sec = _math(nt, 'MULTIPLY',
                                  _map_range(nt, az, 0.78, 0.83, 0.0, 1.0),
                                  _map_range(nt, abs_y_m, 0.25, 0.55, 0.0, 0.65))
                    # Subtle diagonal crimson accent block on turret lower rear shoulder
                    t_diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', x_m, 0.45), _math(nt, 'MULTIPLY', y_m, 0.65))
                    m_acc = _math(nt, 'MULTIPLY',
                                  _map_range(nt, t_diag, -0.55, -0.50, 0.0, 1.0),
                                  _map_range(nt, t_diag, -0.42, -0.37, 1.0, 0.0))
                    m_acc = _math(nt, 'MULTIPLY', m_acc, _map_range(nt, az, 0.72, 0.78, 0.0, 1.0))
                    # Razor cyan hairline along turret roof perimeter
                    m_met = _math(nt, 'MULTIPLY',
                                  _map_range(nt, az, 0.880, 0.888, 0.0, 1.0),
                                  _map_range(nt, az, 0.896, 0.904, 1.0, 0.0))
                    m_drk = _map_range(nt, az, 0.70, 0.74, 1.0, 0.0)
                else:
                    # Hull body: matte obsidian base + cool slate upper bevels + diagonal twin split on UFP/roof
                    # Diagonal centerline split: u_split = Y + 0.16 * X (angled across nose & roof)
                    u_split = _math(nt, 'ADD', y_m, _math(nt, 'MULTIPLY', x_m, 0.14))
                    abs_split = _math(nt, 'ABSOLUTE', u_split)
                    is_top_or_ufp = _map_range(nt, sep_n.outputs['Z'], 0.35, 0.52, 0.0, 1.0)

                    # Cool slate metallic-gray geometric bevel panels on upper fenders & front glacis shoulders
                    diag_s = _math(nt, 'ADD', _math(nt, 'MULTIPLY', x_m, 0.52), _math(nt, 'MULTIPLY', abs_y_m, 0.75))
                    sf = _math(nt, 'FRACT', _math(nt, 'MULTIPLY', diag_s, 0.48))
                    m_sec = _math(nt, 'MULTIPLY',
                                  _map_range(nt, sf, 0.56, 0.60, 0.0, 0.85),
                                  _map_range(nt, az, 0.44, 0.50, 0.0, 1.0))

                    # High-contrast diagonal crimson/pop geometric blocks on UFP/roof flanks (outside centerline)
                    g_diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', x_m, 0.72), _math(nt, 'MULTIPLY', abs_y_m, -0.58))
                    gf = _math(nt, 'FRACT', _math(nt, 'MULTIPLY', g_diag, 0.55))
                    pop_block = _math(nt, 'MULTIPLY',
                                      _map_range(nt, gf, 0.74, 0.77, 0.0, 1.0),
                                      _map_range(nt, gf, 0.88, 0.91, 1.0, 0.0))
                    # Apply pop geometric slashes on UFP & outer roof shoulders + side front fender corner
                    ufp_roof_gate = _math(nt, 'MULTIPLY', is_top_or_ufp, _map_range(nt, abs_split, 0.22, 0.34, 0.0, 1.0))
                    m_acc = _math(nt, 'MULTIPLY', pop_block, ufp_roof_gate)

                    # Crisp fluorescent-cyan diagonal centerline bolt splitting UFP & roof + sleek side upper rail
                    cyan_center = _math(nt, 'MULTIPLY',
                                        _map_range(nt, abs_split, 0.035, 0.055, 1.0, 0.0),
                                        is_top_or_ufp)
                    cyan_rail = _math(nt, 'MULTIPLY',
                                      _math(nt, 'MULTIPLY',
                                            _map_range(nt, z_m, 2.02, 2.035, 0.0, 1.0),
                                            _map_range(nt, z_m, 2.055, 2.070, 1.0, 0.0)),
                                      _map_range(nt, abs_y_m, 1.15, 1.28, 0.0, 1.0))
                    m_met = _math(nt, 'MAXIMUM', cyan_center, cyan_rail)
                    m_drk = _map_range(nt, az, 0.34, 0.40, 1.0, 0.0)
            elif pattern == "geometric_split":
                diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.72), _math(nt, 'MULTIPLY', nz, 0.65))
                m_sec = _map_range(nt, diag, 0.64, 0.650, 0.0, 1.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, diag, 0.638, 0.643, 0.0, 1.0),
                              _map_range(nt, diag, 0.648, 0.653, 1.0, 0.0))
                m_drk = low_hull_drk
            elif pattern == "solid_tactical":
                m_sec = _map_range(nt, nz, 0.66, 0.68, 0.0, 1.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, nz, 0.36, 0.37, 0.0, 1.0),
                              _map_range(nt, nz, 0.38, 0.39, 1.0, 0.0))
                m_drk = low_hull_drk
            else:  # clean_split
                diag = _math(nt, 'ADD', _math(nt, 'MULTIPLY', nx, 0.55), _math(nt, 'MULTIPLY', nz, 0.80))
                m_sec = _map_range(nt, diag, 0.74, 0.76, 0.0, 1.0)
                m_acc = _math(nt, 'MULTIPLY',
                              _map_range(nt, nz, 0.26, 0.27, 0.0, 1.0),
                              _map_range(nt, nz, 0.285, 0.295, 1.0, 0.0))
                m_drk = low_hull_drk
            if base_coat_cfg.get("hazard_stripes", False) and part_role == "body":
                # Industrial diagonal hazard stripes along lower side-skirt hem (inspired by A3 Panther Agir & A4 Abrams Noa)
                armor_z_max_h = min(mx.z, mn.z + 2.75)
                az_h = _map_range(nt, sep_p.outputs['Z'], mn.z, armor_z_max_h, 0.0, 1.0)
                hz_band = _math(nt, 'MULTIPLY',
                                _math(nt, 'MULTIPLY', _map_range(nt, az_h, 0.245, 0.252, 0.0, 1.0), _map_range(nt, az_h, 0.282, 0.290, 1.0, 0.0)),
                                _map_range(nt, abs_ny, 0.72, 0.78, 0.0, 1.0))
                hz_diag = _math(nt, 'FRACT', _math(nt, 'ADD', _math(nt, 'MULTIPLY', sep_p.outputs['X'], 5.8), _math(nt, 'MULTIPLY', sep_p.outputs['Z'], 5.8)))
                hz_bar = _math(nt, 'MULTIPLY', hz_band, _map_range(nt, hz_diag, 0.48, 0.52, 0.0, 1.0))
                m_drk = _math(nt, 'MAXIMUM', m_drk, hz_band)
                m_acc = _math(nt, 'MAXIMUM', m_acc, hz_bar)

        # Radial wheels for ground body (can be disabled via base_coat.use_radial_wheels=false for skirted tracked MBTs)
        use_rad_wheels = bool(base_coat_cfg.get("use_radial_wheels", True))
        r_min, w_meta = _build_wheel_rmin(nt, sep_p) if (not is_air and part_role == "body" and wheels and use_rad_wheels) else (None, None)
        if r_min is not None:
            r_tire, y_gate = w_meta
            m_tire_all = _math(nt, 'MULTIPLY', _map_range(nt, r_min, r_tire + 0.020, r_tire + 0.032, 1.0, 0.0), y_gate)
            m_hub = _math(nt, 'MULTIPLY', _map_range(nt, r_min, r_tire * 0.55, r_tire * 0.58, 1.0, 0.0), y_gate)
            m_lip = _math(nt, 'MULTIPLY',
                          _math(nt, 'MULTIPLY',
                                _map_range(nt, r_min, r_tire * 0.49, r_tire * 0.51, 0.0, 1.0),
                                _map_range(nt, r_min, r_tire * 0.56, r_tire * 0.58, 1.0, 0.0)),
                          y_gate)
            m_cap = _math(nt, 'MULTIPLY', _map_range(nt, r_min, r_tire * 0.14, r_tire * 0.16, 1.0, 0.0), y_gate)
            m_rubber = _math(nt, 'MULTIPLY', m_tire_all, _math(nt, 'SUBTRACT', 1.0, m_hub, clamp=True))
        else:
            m_tire_all = m_hub = m_lip = m_cap = m_rubber = None

        if mode == "phys":
            comb = nt.nodes.new('ShaderNodeCombineColor')
            if m_rubber is not None:
                nt.links.new(m_rubber, comb.inputs['Red'])
                nt.links.new(m_hub, comb.inputs['Green'])
                nt.links.new(_math(nt, 'MAXIMUM', m_lip, m_cap), comb.inputs['Blue'])
            else:
                comb.inputs['Red'].default_value = 0.0
                comb.inputs['Green'].default_value = 0.0
                comb.inputs['Blue'].default_value = 0.0
            return comb.outputs['Color']

        if mode == "zones":
            comb = nt.nodes.new('ShaderNodeCombineColor')
            nt.links.new(m_acc, comb.inputs['Red'])
            nt.links.new(m_drk, comb.inputs['Green'])
            nt.links.new(m_met, comb.inputs['Blue'])
            return comb.outputs['Color']

        # mode == 'color'
        col = _mix_col(nt, m_sec, c_pri, c_sec)
        col = _mix_col(nt, m_drk, col, c_drk)
        col = _mix_col(nt, m_acc, col, c_acc)
        col = _mix_col(nt, m_met, col, c_trm)
        if m_rubber is not None:
            col = _mix_col(nt, m_tire_all, col, c_rub)
            col = _mix_col(nt, m_hub, col, c_hub)
            col = _mix_col(nt, m_lip, col, c_lip)
            col = _mix_col(nt, m_cap, col, c_cap)
        return col

    # ---------------- 1. Bake Base Coats & Zone Masks for All Parts (with Incremental Cache) ----------------
    cached_parts = job.get("cached_parts") or {}
    manifest = {
        "unit_id": prof["unit_id"],
        "vehicle_type": prof["vehicle_type"],
        "skin_name": spec.get("skin_name", "custom"),
        "gpu_backend": gpu_backend,
        "style": style_key,
        "pbr_preset": job["pbr_preset"],
        "pattern": pattern,
        "base_cache_key": job.get("base_cache_key"),
        "parts": {},
        "decals": [],
    }

    part_jobs = []
    pg = prof.get("primary_groups") or {}
    if pg.get("body", {}).get("slots"):
        part_jobs.append(("body", pg["body"]["prefix"], pg["body"].get("albedo_suffix", "c"), pg["body"]["slots"], res_max))
    if pg.get("turret", {}).get("slots"):
        part_jobs.append(("turret", pg["turret"]["prefix"], "c", pg["turret"]["slots"], res_max))
    if pg.get("gun", {}).get("slots"):
        part_jobs.append(("gun", pg["gun"]["prefix"], "c", pg["gun"]["slots"], min(2048, res_max)))
    for ak, ainfo in (prof.get("ground_addon_groups") or {}).items():
        if ainfo.get("faces", 0) >= 200 and ainfo.get("slots"):
            safe_k = re.sub(r'[^a-zA-Z0-9_]+', '_', ak)
            part_jobs.append((f"addon_{safe_k}", ak, "c", ainfo["slots"], min(2048, res_max)))

    part_res_lookup = {}
    part_slots_lookup = {}
    parts_baked = 0
    parts_cached = 0

    for role, prefix, suf, slots, cap_w in part_jobs:
        w, h = _slot_size(slots, cap_w)
        part_res_lookup[role] = (w, h)
        part_slots_lookup[role] = set(slots)
        if role in cached_parts:
            manifest["parts"][role] = cached_parts[role]
            parts_cached += 1
            print(f"CACHE_HIT_PART: {role} ({w}x{h})")
            continue
        base_png = out_dir / f"{role}_base_c.png"
        zones_png = out_dir / f"{role}_zones_msk.png"
        bake_node(create_submesh(f"bc_{role}", set(slots)), lambda nt, r=role: _build_base_shader(nt, r, "color"), w, h, base_png, margin=12, is_noncolor=False)
        bake_node(create_submesh(f"zn_{role}", set(slots)), lambda nt, r=role: _build_base_shader(nt, r, "zones"), w, h, zones_png, margin=8, is_noncolor=True)

        p_entry = {
            "role": role,
            "prefix": prefix,
            "albedo_suffix": suf,
            "size": [w, h],
            "base_c": str(base_png),
            "zones_msk": str(zones_png),
        }
        if role == "body" and not is_air:
            phys_png = out_dir / "body_phys_msk.png"
            bake_node(create_submesh("phys_body", set(slots)), lambda nt: _build_base_shader(nt, "body", "phys"), w, h, phys_png, margin=8, is_noncolor=True)
            p_entry["phys_msk"] = str(phys_png)
        manifest["parts"][role] = p_entry
        parts_baked += 1

    # ---------------- 2. Bake Declarative 3D Projected Decals ----------------
    safe_zones = prof.get("safe_zones") or {}

    def _default_frame(zname):
        z = zname.lower()
        if z in ("engine_deck", "hull_top", "turret_top", "top_planform", "top_wing_left", "top_wing_right", "top_spine"):
            return (0, -1, 0), (1, 0, 0), (0, 0, 1), 0.65
        if z in ("bottom_belly",):
            return (0, 1, 0), (1, 0, 0), (0, 0, -1), 0.45
        if z in ("left_side", "turret_left", "tail_left", "fuselage_left"):
            return (-1, 0, 0), (0, 0, 1), (0, 1, 0), 0.55
        if z in ("right_side", "turret_right", "tail_right", "fuselage_right"):
            return (1, 0, 0), (0, 0, 1), (0, -1, 0), 0.55
        if z in ("rear_hull", "turret_rear"):
            return (0, -1, 0), (0, 0, 1), (-1, 0, 0), 0.55
        return (0, 1, 0), (-0.85, 0, 0.52), (0.52, 0, 0.85), 0.55

    decals_baked = 0
    decals_cached = 0
    for pdec in job["prepared_decals"]:
        idx = pdec["index"]
        did = pdec["id"]
        dec = pdec["spec"]
        if pdec.get("cached") and pdec.get("cached_manifest"):
            dm_cached = dict(pdec["cached_manifest"])
            dm_cached["z_order"] = int(dec.get("z_order", 10 + idx))
            dm_cached["allow_uv_conflict"] = bool(dec.get("allow_uv_conflict", False))
            dm_cached["allow_lr_mirror"] = bool(dec.get("allow_lr_mirror", False))
            manifest["decals"].append(dm_cached)
            decals_cached += 1
            print(f"CACHE_HIT_DECAL: {did}")
            continue
        zone = str(dec.get("zone") or "engine_deck")
        zi = safe_zones.get(zone)

        target = str(dec.get("target") or (zi["target"] if zi else "body"))
        if target not in part_slots_lookup:
            print(f"WARN: Decal '{did}' target '{target}' not found in vehicle slots; skipping.")
            continue

        slots_set = part_slots_lookup[target]
        w, h = part_res_lookup[target]
        scale = float(dec.get("scale", 0.90))
        off = dec.get("offset") or [0.0, 0.0]
        off_u, off_v = float(off[0]), float(off[1])
        opacity = max(0.0, min(1.0, float(dec.get("opacity", 1.0))))
        placement = str(dec.get("placement") or ("safe_circle" if pdec["is_circle"] else "safe_rect")).lower()
        fit_mode = str(dec.get("fit") or "contain").lower()

        if dec.get("custom_frame"):
            cf = dec["custom_frame"]
            t_u = tuple(cf["t_u"])
            t_v = tuple(cf["t_v"])
            n_proj = tuple(cf["n_proj"])
            n_dot_min = float(dec.get("normal_min", cf.get("n_dot_min", 0.65)))
            depth_range = cf.get("depth_range")
        elif zi:
            t_u = tuple(zi["frame"]["t_u"])
            t_v = tuple(zi["frame"]["t_v"])
            n_proj = tuple(zi["frame"]["n_proj"])
            n_dot_min = float(dec.get("normal_min", zi["frame"]["n_dot_min"]))
            depth_range = zi["frame"].get("depth_range")
        else:
            t_u, t_v, n_proj, n_dot_min = _default_frame(zone)
            n_dot_min = float(dec.get("normal_min", n_dot_min))
            depth_range = None

        # Compute exact world-meter projection box [u0, u1, v0, v1]
        if placement in ("manual", "bounds") and dec.get("bounds") and len(dec["bounds"]) == 4:
            u0, u1, v0, v1 = [float(b) for b in dec["bounds"]]
        elif zi and (placement == "safe_circle" or pdec["is_circle"]):
            sc = zi["safe_circle"]
            max_r = float(sc["max_radius"])
            cu = float(sc["center_u"]) + off_u * max_r
            cv = float(sc["center_v"]) + off_v * max_r
            rad = max(0.03, max_r * scale)
            # Prepared circle fills r <= 0.94 of canvas, so half-box = rad / 0.94 guarantees circle radius == rad!
            half = rad / 0.94
            u0, u1 = cu - half, cu + half
            v0, v1 = cv - half, cv + half
        elif zi:
            box_key = "valid_bbox" if placement == "valid_bbox" else "safe_rect"
            sr = zi[box_key]
            bw = max(0.05, float(sr["u_max"]) - float(sr["u_min"]))
            bh = max(0.05, float(sr["v_max"]) - float(sr["v_min"]))
            cx = 0.5 * (float(sr["u_min"]) + float(sr["u_max"])) + off_u * bw
            cy = 0.5 * (float(sr["v_min"]) + float(sr["v_max"])) + off_v * bh
            target_w = bw * scale
            target_h = bh * scale
            img_ar = float(pdec["aspect"])
            if fit_mode == "stretch":
                fw, fh = target_w, target_h
            elif fit_mode == "cover":
                if target_w / max(target_h, 1e-4) > img_ar:
                    fw, fh = target_w, target_w / img_ar
                else:
                    fw, fh = target_h * img_ar, target_h
            else:  # contain (default: zero aspect distortion & stays strictly inside safe_rect!)
                if target_w / max(target_h, 1e-4) > img_ar:
                    fh, fw = target_h, target_h * img_ar
                else:
                    fw, fh = target_w, target_w / img_ar
            u0, u1 = cx - 0.5 * fw, cx + 0.5 * fw
            v0, v1 = cy - 0.5 * fh, cy + 0.5 * fh
        else:
            # Fallback if safe_zone wasn't detected
            half = max(sz.x, sz.y) * 0.22 * scale
            u0, u1, v0, v1 = -half, half, -half, half

        img_c_bl = bpy.data.images.load(pdec["src_c"])
        img_c_bl.colorspace_settings.name = 'sRGB'
        img_m_bl = bpy.data.images.load(pdec["src_m"])
        img_m_bl.colorspace_settings.name = 'Non-Color'

        def _build_decal_shader(nt, mode="color"):
            geo = nt.nodes.new('ShaderNodeNewGeometry')

            def _dot(vec_out, axis_tuple):
                vm = nt.nodes.new('ShaderNodeVectorMath')
                vm.operation = 'DOT_PRODUCT'
                nt.links.new(vec_out, vm.inputs[0])
                vm.inputs[1].default_value = axis_tuple
                return vm.outputs['Value']

            u_val = _dot(geo.outputs['Position'], t_u)
            v_val = _dot(geo.outputs['Position'], t_v)
            n_dot = _dot(geo.outputs['Normal'], n_proj)

            # Unclamped normalized [0..1] UV coordinates + CLIP texture extension = zero edge stretch!
            uu = _map_range(nt, u_val, u0, u1, 0.0, 1.0, clamp=False)
            vv = _map_range(nt, v_val, v0, v1, 0.0, 1.0, clamp=False)
            comb = nt.nodes.new('ShaderNodeCombineXYZ')
            nt.links.new(uu, comb.inputs['X'])
            nt.links.new(vv, comb.inputs['Y'])
            comb.inputs['Z'].default_value = 0.0

            tex = nt.nodes.new('ShaderNodeTexImage')
            tex.extension = 'CLIP'
            tex.interpolation = 'Cubic'
            tex.image = img_c_bl if mode == "color" else img_m_bl
            nt.links.new(comb.outputs['Vector'], tex.inputs['Vector'])

            if mode == "color":
                return tex.outputs['Color']

            # Mask mode: multiply texture alpha by strict smooth normal gate * depth slab gate * box guard * opacity
            n_gate = _map_range(nt, n_dot, max(0.05, n_dot_min - 0.10), min(0.99, n_dot_min + 0.05), 0.0, 1.0, clamp=True, interp='SMOOTHSTEP')
            # Box guard ensures 0 outside [0, 1]^2 regardless of Cubic filter overshoot
            gu = _math(nt, 'MULTIPLY', _map_range(nt, uu, 0.0, 0.005, 0.0, 1.0), _map_range(nt, uu, 0.995, 1.0, 1.0, 0.0))
            gv = _math(nt, 'MULTIPLY', _map_range(nt, vv, 0.0, 0.005, 0.0, 1.0), _map_range(nt, vv, 0.995, 1.0, 1.0, 0.0))
            box_g = _math(nt, 'MULTIPLY', gu, gv)

            m_out = _math(nt, 'MULTIPLY', tex.outputs['Color'], n_gate)
            m_out = _math(nt, 'MULTIPLY', m_out, box_g)
            if depth_range is not None and len(depth_range) == 2:
                d_val = _dot(geo.outputs['Position'], n_proj)
                d_lo = _map_range(nt, d_val, depth_range[0] - 0.04, depth_range[0] + 0.02, 0.0, 1.0, clamp=True)
                d_hi = _map_range(nt, d_val, depth_range[1] - 0.02, depth_range[1] + 0.04, 1.0, 0.0, clamp=True)
                m_out = _math(nt, 'MULTIPLY', m_out, _math(nt, 'MULTIPLY', d_lo, d_hi))
            if opacity < 0.999:
                m_out = _math(nt, 'MULTIPLY', m_out, opacity)

            rgb_m = nt.nodes.new('ShaderNodeCombineColor')
            nt.links.new(m_out, rgb_m.inputs['Red'])
            nt.links.new(m_out, rgb_m.inputs['Green'])
            nt.links.new(m_out, rgb_m.inputs['Blue'])
            return rgb_m.outputs['Color']

        # CRITICAL: Filter decal bake submesh to ONLY outer faces facing N_proj within the projection slab & box!
        # Prevents double-sided armor backfaces (Normal=-N sharing same UV pixel) from overwriting outer decal mask with 0!
        tu_v = Vector(t_u)
        tv_v = Vector(t_v)
        np_v = Vector(n_proj)
        pad_u = max(0.08, (u1 - u0) * 0.12)
        pad_v = max(0.08, (v1 - v0) * 0.12)
        n_face_min = max(0.05, n_dot_min - 0.18)

        def _decal_face_pred(c_w, n_w):
            if n_w.dot(np_v) < n_face_min:
                return False
            cu_f = c_w.dot(tu_v)
            cv_f = c_w.dot(tv_v)
            if cu_f < (u0 - pad_u) or cu_f > (u1 + pad_u) or cv_f < (v0 - pad_v) or cv_f > (v1 + pad_v):
                return False
            if depth_range is not None and len(depth_range) == 2:
                cd_f = c_w.dot(np_v)
                if cd_f < (depth_range[0] - 0.12) or cd_f > (depth_range[1] + 0.12):
                    return False
            return True

        out_c = out_dir / f"decal_{idx:02d}_{did}_c.png"
        out_m = out_dir / f"decal_{idx:02d}_{did}_m.png"
        bake_node(create_submesh(f"dc_{idx}_{did}", slots_set, pred=_decal_face_pred), lambda nt: _build_decal_shader(nt, "color"), w, h, out_c, margin=4, is_noncolor=False)
        bake_node(create_submesh(f"dm_{idx}_{did}", slots_set, pred=_decal_face_pred), lambda nt: _build_decal_shader(nt, "mask"),  w, h, out_m, margin=4, is_noncolor=True)

        bpy.data.images.remove(img_c_bl)
        bpy.data.images.remove(img_m_bl)

        manifest["decals"].append({
            "index": idx,
            "id": did,
            "zone": zone,
            "target": target,
            "shape": str(dec.get("shape") or "soft_rect"),
            "placement": placement,
            "aspect": float(pdec.get("aspect", 1.0)),
            "cache_key": pdec.get("cache_key"),
            "z_order": int(dec.get("z_order", 10 + idx)),
            "allow_uv_conflict": bool(dec.get("allow_uv_conflict", False)),
            "allow_lr_mirror": bool(dec.get("allow_lr_mirror", False)),
            "bounds_uv_m": [round(u0, 4), round(u1, 4), round(v0, 4), round(v1, 4)],
            "baked_c": str(out_c),
            "baked_m": str(out_m),
        })
        decals_baked += 1

    manifest["cache_stats"] = {
        "parts_total": parts_baked + parts_cached,
        "parts_baked": parts_baked,
        "parts_cached": parts_cached,
        "decals_total": decals_baked + decals_cached,
        "decals_baked": decals_baked,
        "decals_cached": decals_cached,
    }
    manifest_path = out_dir / "bake_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"MANIFEST_SAVED: {manifest_path} (parts={parts_baked}b/{parts_cached}c, decals={decals_baked}b/{decals_cached}c, gpu={gpu_backend})")


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else argv[1:]

    ap = argparse.ArgumentParser(description="Declarative 3D Cycles GPU skin baker for War Thunder.")
    ap.add_argument("--blender-inner", action="store_true", help="Internal flag when running inside Blender")
    ap.add_argument("--job-json", default=None, help="Internal baked job config path")
    ap.add_argument("--init-spec", action="store_true", help="Generate a starter skin_spec.json from vehicle_profile.json")
    ap.add_argument("--profile", default=None, help="Path to vehicle_profile.json (used with --init-spec)")
    ap.add_argument("--blueprint", default=None, help="Optional design_blueprint.json (used with --init-spec)")
    ap.add_argument("--skin-name", default=None, help="Target skin folder name (used with --init-spec)")
    ap.add_argument("--out", default="skin_spec.json", help="Output path for --init-spec")
    ap.add_argument("--spec", default=None, help="Path to declarative skin_spec.json")
    ap.add_argument("--out-dir", default=None, help="Output directory for baked layers & manifest")
    ap.add_argument("--res", type=int, default=4096, help="Max texture width for body/turret baking (default 4096)")
    ap.add_argument("--force", action="store_true", help="Ignore SHA-256 incremental cache and re-bake all parts & decals")
    ap.add_argument("--brief", action="store_true", help="Compact JSON receipt mode (redirects verbose Blender logs to _logs/)")
    ap.add_argument("--blender-exe", default=None)
    ap.add_argument("--work-dir", default=None)
    args = ap.parse_args(argv)

    if args.blender_inner:
        _run_blender_inner(args)
    elif args.init_spec:
        if not args.profile:
            raise SystemExit("ERROR: --init-spec requires --profile <vehicle_profile.json>")
        _cmd_init_spec(args)
    else:
        if not args.spec:
            raise SystemExit("ERROR: Provide --spec <skin_spec.json> or --init-spec")
        _run_outer(args)


if __name__ == "__main__":
    main()
