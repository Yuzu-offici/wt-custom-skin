"""
Image-Driven War Thunder Custom Skin Style & Color Engine (analyze_ref_style.py).

Given one or more player-provided reference images, this module:
  1. Analyzes perceptual visual DNA (brightness, saturation, dark/bright ratios,
     warm/cool balance, edge complexity, and dominant hue families) in CIELAB & HSV.
  2. Performs CIELAB K-Means clustering and semantically assigns 5 vehicle-ready
     engineering color roles (avoiding raw skin-tone hull paint):
       - primary_base    (main armor coat)
       - secondary_panel (geometric split / turret contrast)
       - dark_frame      (structural anchor / gun mantlet / skirts)
       - accent_stripe   (pinstripes / racing stripes / wheel outer lip)
       - trim_highlight  (chrome / champagne gold / brushed metal / edge bevel)
     plus a coordinated 4-layer wheel/tire palette.
  3. Automatically recommends Top-3 (Livery Style x PBR Surface Preset) designs
     tailored to the player's artwork, while still allowing manual style/PBR overrides.
  4. Emits a machine-readable `design_blueprint.json` consumable directly by
     make_concept_board.py, Blender Cycles bake scripts, and wt_skin_toolkit.py.

Usage:
  python analyze_ref_style.py --ref artwork.jpg [--ref back.jpg] --out-json design_blueprint.json
  python analyze_ref_style.py --ref artwork.jpg --vehicle-type air --style auto --pbr-preset auto
"""

import argparse
import colorsys
import json
import math
import os
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wt_skin_toolkit import LIVERY_STYLES, PBR_PRESETS, resolve_style_combo


def rgb_to_hex(rgb):
    r, g, b = [int(max(0, min(255, round(v)))) for v in rgb]
    return f"#{r:02X}{g:02X}{b:02X}"


def rgb_to_hsv_deg(rgb):
    r, g, b = [float(v) / 255.0 for v in rgb]
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    return h * 360.0, s, v


def hsv_deg_to_rgb(h_deg, s, v):
    r, g, b = colorsys.hsv_to_rgb((h_deg % 360.0) / 360.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def rgb_to_lab_single(rgb):
    px = np.uint8([[[int(rgb[0]), int(rgb[1]), int(rgb[2])]]])
    lab = cv2.cvtColor(px, cv2.COLOR_RGB2LAB).astype(np.float32)[0, 0]
    # Convert OpenCV [0..255] Lab to approximate standard L[0..100], a[-128..127], b[-128..127]
    return np.array([lab[0] * (100.0 / 255.0), lab[1] - 128.0, lab[2] - 128.0], dtype=np.float32)


def lab_distance(rgb1, rgb2):
    d = rgb_to_lab_single(rgb1) - rgb_to_lab_single(rgb2)
    return float(np.linalg.norm(d))


def is_skin_tone(h, s, v):
    """Detect anime/portrait warm skin tones so they do not become the tank's primary hull paint."""
    return (6.0 <= h <= 42.0) and (0.10 <= s <= 0.52) and (0.58 <= v <= 0.97)


def _sample_single_image(p):
    im = Image.open(p).convert("RGB")
    w, h = im.size
    mx, my = int(w * 0.04), int(h * 0.04)
    if w > 80 and h > 80:
        im = im.crop((mx, my, w - mx, h - my))
    im.thumbnail((280, 280), Image.Resampling.LANCZOS)
    arr = np.array(im, dtype=np.uint8)
    flat = arr.reshape(-1, 3)
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 80, 180)
    return flat, float((edges > 0).mean())


def _sample_images(image_paths):
    rgb_samples = []
    edge_scores = []
    for p in image_paths:
        flat, es = _sample_single_image(p)
        rgb_samples.append(flat)
        edge_scores.append(es)

    merged = np.concatenate(rgb_samples, axis=0)
    if len(merged) > 90000:
        idx = np.linspace(0, len(merged) - 1, 90000, dtype=np.int64)
        merged = merged[idx]
    return merged, float(np.mean(edge_scores))


def _analyze_per_image_signatures(image_paths):
    """Compute lightweight per-image color signature for multi-image palette conflict detection."""
    sigs = []
    for idx, p in enumerate(image_paths, 1):
        flat, es = _sample_single_image(p)
        clusters = _extract_lab_clusters(flat, k=5)
        dna = _compute_visual_dna(flat, clusters, es)
        non_skin = [c for c in clusters if not c["skin"]] or clusters
        dom = non_skin[0]
        if dna["warm_ratio"] > dna["cool_ratio"] + 0.12:
            temp = "暖色调"
        elif dna["cool_ratio"] > dna["warm_ratio"] + 0.12:
            temp = "冷色调"
        else:
            temp = "中性"
        sigs.append({
            "index": idx,
            "file": Path(p).name,
            "path": str(p),
            "dominant_rgb": list(dom["rgb"]),
            "dominant_hex": dom["hex"],
            "mean_brightness": dna["mean_brightness"],
            "mean_saturation": dna["mean_saturation"],
            "warm_ratio": dna["warm_ratio"],
            "cool_ratio": dna["cool_ratio"],
            "temp_cn": temp,
            "summary_cn": dna["summary_cn"],
        })
    return sigs


def _detect_multi_image_conflict(sigs, anchor_indices=None):
    """Detect significant hue/brightness/temperature divergence across multiple player reference images."""
    if len(sigs) <= 1:
        return {
            "image_count": len(sigs),
            "has_conflict": False,
            "max_delta_e": 0.0,
            "max_brightness_diff": 0.0,
            "temp_clash": False,
            "anchor_indices": anchor_indices or ([1] if sigs else []),
            "per_image": sigs,
            "strategy_cn": "单图全自动取色与风格推演",
        }

    max_de = 0.0
    max_dv = 0.0
    temp_clash = False
    for i in range(len(sigs)):
        for j in range(i + 1, len(sigs)):
            de = lab_distance(sigs[i]["dominant_rgb"], sigs[j]["dominant_rgb"])
            dv = abs(sigs[i]["mean_brightness"] - sigs[j]["mean_brightness"])
            max_de = max(max_de, de)
            max_dv = max(max_dv, dv)
            if (sigs[i]["temp_cn"] == "暖色调" and sigs[j]["temp_cn"] == "冷色调") or (
                sigs[i]["temp_cn"] == "冷色调" and sigs[j]["temp_cn"] == "暖色调"
            ):
                temp_clash = True

    has_conflict = bool(max_de > 34.0 or max_dv > 0.26 or temp_clash)
    used_anchors = anchor_indices or ([1] if has_conflict else list(range(1, len(sigs) + 1)))

    if has_conflict:
        if len(used_anchors) == 1:
            a_idx = used_anchors[0]
            strategy = (
                f"检测到多张参考图色调存在明显差异（ΔE={max_de:.1f}, 明度差={max_dv:.2f}）；"
                f"已锁定图 {a_idx}（{sigs[a_idx - 1]['file']}）作为整车配色主锚点，其余图片仅作局部贴图并自动做边缘调色融合，避免色调紊乱。"
            )
        else:
            strategy = (
                f"检测到多张参考图色调存在明显差异（ΔE={max_de:.1f}, 明度差={max_dv:.2f}）；"
                f"当前按用户指定联合取色，建议如需更统一底色可通过 --palette-anchor 1 锁定单张主图。"
            )
    else:
        if len(used_anchors) == 1:
            a_idx = used_anchors[0]
            strategy = f"多图色调协调（ΔE={max_de:.1f}），当前按指定以图 {a_idx} 为整车配色基准，其余图片用于指定部位贴图。"
        else:
            strategy = f"多图色调协调一致（ΔE={max_de:.1f}），已自动融合全部参考图提取整车工程色板。"

    return {
        "image_count": len(sigs),
        "has_conflict": has_conflict,
        "max_delta_e": round(max_de, 1),
        "max_brightness_diff": round(max_dv, 3),
        "temp_clash": temp_clash,
        "anchor_indices": used_anchors,
        "per_image": sigs,
        "strategy_cn": strategy,
    }


def _extract_lab_clusters(rgb_flat, k=10):
    img_like = rgb_flat.reshape(-1, 1, 3)
    lab_u8 = cv2.cvtColor(img_like, cv2.COLOR_RGB2LAB).reshape(-1, 3).astype(np.float32)

    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 35, 0.8)
    _, labels, centers_lab = cv2.kmeans(lab_u8, k, None, criteria, 6, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.flatten(), minlength=k).astype(np.float32)
    ratios = counts / max(float(counts.sum()), 1.0)

    centers_u8 = np.clip(np.round(centers_lab), 0, 255).astype(np.uint8).reshape(-1, 1, 3)
    centers_rgb = cv2.cvtColor(centers_u8, cv2.COLOR_LAB2RGB).reshape(-1, 3)

    clusters = []
    for i in range(k):
        rgb = tuple(int(x) for x in centers_rgb[i])
        h, s, v = rgb_to_hsv_deg(rgb)
        clusters.append({
            "rgb": rgb,
            "hex": rgb_to_hex(rgb),
            "ratio": float(ratios[i]),
            "h": round(h, 1),
            "s": round(s, 3),
            "v": round(v, 3),
            "skin": is_skin_tone(h, s, v),
        })
    clusters.sort(key=lambda c: -c["ratio"])
    return clusters


def _compute_visual_dna(rgb_flat, clusters, edge_density):
    hsv_u8 = cv2.cvtColor(rgb_flat.reshape(-1, 1, 3), cv2.COLOR_RGB2HSV).reshape(-1, 3)
    h_deg = hsv_u8[:, 0].astype(np.float32) * 2.0
    s_f = hsv_u8[:, 1].astype(np.float32) / 255.0
    v_f = hsv_u8[:, 2].astype(np.float32) / 255.0

    mean_v = float(v_f.mean())
    mean_s = float(s_f.mean())
    dark_ratio = float((v_f < 0.28).mean())
    bright_ratio = float((v_f > 0.76).mean())
    vivid_ratio = float(((s_f > 0.45) & (v_f > 0.30)).mean())

    # Warm vs cool among chromatic pixels
    chrom = s_f > 0.14
    if chrom.sum() > 200:
        hc = h_deg[chrom]
        warm = ((hc <= 65.0) | (hc >= 315.0)).mean()
        cool = ((hc >= 150.0) & (hc <= 265.0)).mean()
        olive_tan = ((hc >= 28.0) & (hc <= 115.0) & (s_f[chrom] < 0.48)).mean()
        pink_red = (((hc <= 22.0) | (hc >= 318.0)) & (s_f[chrom] > 0.25)).mean()
    else:
        warm, cool, olive_tan, pink_red = 0.25, 0.35, 0.15, 0.05

    skin_ratio = sum(c["ratio"] for c in clusters if c["skin"])
    contrast = float(np.percentile(v_f, 92) - np.percentile(v_f, 8))

    if warm > cool + 0.12:
        temp_label = "暖色调"
    elif cool > warm + 0.12:
        temp_label = "冷色调"
    else:
        temp_label = "冷暖平衡"

    if mean_v >= 0.66:
        bright_label = "高明度清透"
    elif mean_v <= 0.36:
        bright_label = "深邃暗调"
    else:
        bright_label = "均衡中明度"

    if mean_s >= 0.44:
        sat_label = "高饱和鲜明"
    elif mean_s <= 0.20:
        sat_label = "低饱和克制"
    else:
        sat_label = "中等柔和饱和"

    return {
        "mean_brightness": round(mean_v, 3),
        "mean_saturation": round(mean_s, 3),
        "dark_ratio": round(dark_ratio, 3),
        "bright_ratio": round(bright_ratio, 3),
        "vivid_ratio": round(vivid_ratio, 3),
        "warm_ratio": round(float(warm), 3),
        "cool_ratio": round(float(cool), 3),
        "olive_tan_ratio": round(float(olive_tan), 3),
        "pink_red_ratio": round(float(pink_red), 3),
        "skin_ratio": round(float(skin_ratio), 3),
        "contrast": round(contrast, 3),
        "edge_density": round(edge_density, 3),
        "summary_cn": f"{bright_label} · {temp_label} · {sat_label}",
    }


def _assign_engineering_palette(clusters, dna):
    """Assign 5 vehicle-ready engineering paint roles + 4-layer wheel/tire palette."""
    # 1) Primary Base: large area, avoid portrait skin tone when alternatives exist
    def base_score(c):
        score = c["ratio"] * 1.4
        if c["skin"]:
            score *= 0.22
        if c["v"] < 0.10:
            score *= 0.65  # pure black usually works better as dark_frame unless whole image is stealth
        if dna["dark_ratio"] > 0.55 and c["v"] < 0.25:
            score *= 1.6
        return score

    primary = max(clusters, key=base_score)

    # 2) Dark Frame (structural anchor / gun mantlet / skirts)
    dark_cands = [c for c in clusters if c["v"] <= 0.36 and not c["skin"]]
    if dark_cands:
        dark_pick = max(dark_cands, key=lambda c: c["ratio"] * (1.25 - c["v"]))
        dark_rgb = dark_pick["rgb"]
    else:
        # Synthesize a harmonious deep frame color from primary hue
        dark_rgb = hsv_deg_to_rgb(primary["h"], min(0.45, max(0.14, primary["s"] * 0.9)), 0.18)

    # Ensure dark_frame is distinct from primary unless stealth dark base
    if lab_distance(dark_rgb, primary["rgb"]) < 14.0:
        if primary["v"] > 0.35:
            dark_rgb = hsv_deg_to_rgb(primary["h"], min(0.42, primary["s"] + 0.08), max(0.12, primary["v"] * 0.32))
        else:
            dark_rgb = hsv_deg_to_rgb(primary["h"], max(0.06, primary["s"] * 0.65), min(0.28, primary["v"] + 0.09))

    # 3) Secondary Panel (distinct geometric split / turret accent)
    sec_cands = []
    for c in clusters:
        if c["rgb"] == primary["rgb"]:
            continue
        d_p = lab_distance(c["rgb"], primary["rgb"])
        d_d = lab_distance(c["rgb"], dark_rgb)
        if d_p >= 18.0 and d_d >= 15.0:
            sc = c["ratio"] * (0.45 if c["skin"] else 1.0) * (1.0 + 0.35 * c["s"])
            sec_cands.append((sc, c))
    if sec_cands:
        secondary_rgb = max(sec_cands, key=lambda x: x[0])[1]["rgb"]
    else:
        # Fallback: shifted luminance & chroma companion
        sec_v = 0.42 if primary["v"] > 0.65 else 0.72
        secondary_rgb = hsv_deg_to_rgb((primary["h"] + 16.0) % 360.0, min(0.65, primary["s"] + 0.12), sec_v)

    # 4) Accent Stripe (high-chroma focal highlight / pinstripe / wheel rim lip)
    # Dark-base contrast guard (verified on WT Live C3/D1/A3): if primary_base is dark (V < 0.28),
    # guarantee secondary_panel or accent_stripe has crisp bright separation (V >= 0.72) so the vehicle never looks flat/muddy.
    if primary["v"] < 0.28:
        sh, ss, sv = rgb_to_hsv_deg(secondary_rgb)
        if sv < 0.58:
            secondary_rgb = hsv_deg_to_rgb(sh, min(0.28, ss), max(0.76, sv + 0.42))

    acc_cands = []
    for c in clusters:
        d_p = lab_distance(c["rgb"], primary["rgb"])
        d_s = lab_distance(c["rgb"], secondary_rgb)
        d_d = lab_distance(c["rgb"], dark_rgb)
        if d_p >= 22.0 and d_d >= 18.0:
            sc = (0.30 + c["s"] * 1.9) * (0.25 + c["v"] * 1.15) * (0.45 + min(c["ratio"] * 4.0, 1.0))
            if c["v"] < 0.42:
                sc *= 0.45  # avoid overly dark accent on dark rims / skirts
            if d_s < 14.0:
                sc *= 0.55
            if c["skin"]:
                sc *= 0.30
            acc_cands.append((sc, c))
    if acc_cands:
        accent_rgb = max(acc_cands, key=lambda x: x[0])[1]["rgb"]
        ah, as_, av = rgb_to_hsv_deg(accent_rgb)
        min_acc_v = 0.74 if primary["v"] < 0.28 else 0.56
        if av < min_acc_v:
            accent_rgb = hsv_deg_to_rgb(ah, min(0.85, max(0.38, as_)), max(min_acc_v, 0.66))
        elif as_ < 0.25 and dna["mean_saturation"] > 0.16:
            accent_rgb = hsv_deg_to_rgb(ah, min(0.62, as_ + 0.25), max(0.68, av))
    else:
        accent_rgb = (132, 226, 246) if dna["cool_ratio"] >= dna["warm_ratio"] else (230, 206, 158)

    # 5) Trim / Metal Highlight (chrome, champagne gold, or brushed steel)
    if dna["mean_saturation"] < 0.16 and dna["olive_tan_ratio"] > 0.22:
        trim_rgb = (196, 200, 204)
        trim_desc = "拉丝哑钢 / 军事露钢棱边"
    elif dna["warm_ratio"] > dna["cool_ratio"] + 0.08 or (dna["dark_ratio"] > 0.42 and dna["warm_ratio"] > 0.28):
        trim_rgb = (232, 208, 160)
        trim_desc = "镜面香槟金 / 暖色镀层"
    else:
        trim_rgb = (214, 232, 244)
        trim_desc = "液态冷银 / 冰光镀铬"

    # Coordinated 4-layer Wheel & Tire Palette
    dh, ds, dv = rgb_to_hsv_deg(dark_rgb)
    hub_disc_rgb = hsv_deg_to_rgb(dh, min(0.55, ds * 1.05), max(0.14, min(0.28, dv + 0.06)))
    tire_rgb = (22, 26, 32) if dna["cool_ratio"] >= dna["warm_ratio"] else (26, 25, 23)

    palette_roles = [
        {"role": "primary_base",    "label": "主装甲基底",   "ratio": 0.48, "rgb": list(primary["rgb"]),  "hex": rgb_to_hex(primary["rgb"])},
        {"role": "secondary_panel", "label": "几何分色辅色", "ratio": 0.22, "rgb": list(secondary_rgb),   "hex": rgb_to_hex(secondary_rgb)},
        {"role": "dark_frame",      "label": "深色骨架压重", "ratio": 0.16, "rgb": list(dark_rgb),        "hex": rgb_to_hex(dark_rgb)},
        {"role": "accent_stripe",   "label": "高光切线/拉花","ratio": 0.09, "rgb": list(accent_rgb),      "hex": rgb_to_hex(accent_rgb)},
        {"role": "trim_highlight",  "label": "金属镀层/标识","ratio": 0.05, "rgb": list(trim_rgb),        "hex": rgb_to_hex(trim_rgb), "note": trim_desc},
    ]

    wheel_palette = {
        "tire_rubber": {"rgb": list(tire_rgb),     "hex": rgb_to_hex(tire_rgb),     "desc": "360° 哑光低反光纯黑橡胶胎"},
        "hub_disc":    {"rgb": list(hub_disc_rgb), "hex": rgb_to_hex(hub_disc_rgb), "desc": "锻造金属轮毂主体盘"},
        "rim_lip":     {"rgb": list(accent_rgb),   "hex": rgb_to_hex(accent_rgb),   "desc": "外唇环高光点缀圈"},
        "hub_center":  {"rgb": list(trim_rgb),     "hex": rgb_to_hex(trim_rgb),     "desc": "中心轴盖与内金属环"},
    }
    return palette_roles, wheel_palette


def _recommend_style_candidates(dna, vehicle_type="ground"):
    """Score & rank Top-3 (Livery Style x PBR Preset) combinations tailored to the image DNA."""
    cands = []

    def add(style_id, pbr_id, score, reason):
        cands.append({
            "style": style_id,
            "style_label": LIVERY_STYLES[style_id]["label"],
            "pbr_preset": pbr_id,
            "pbr_label": PBR_PRESETS[pbr_id]["label"],
            "score": round(score, 3),
            "reason": reason,
        })

    v = dna["mean_brightness"]
    s = dna["mean_saturation"]
    dk = dna["dark_ratio"]
    br = dna["bright_ratio"]
    warm = dna["warm_ratio"]
    cool = dna["cool_ratio"]
    olive = dna["olive_tan_ratio"]
    pink_red = dna["pink_red_ratio"]
    skin = dna["skin_ratio"]
    edge = dna["edge_density"]

    # 1. Clear bright itasha (aircraft uses air_itasha_silk to prevent sky specular blow-out)
    pbr_itasha = "air_itasha_silk" if vehicle_type == "air" else "gloss_porcelain"
    sc_itasha_porcelain = 0.62 + 0.52 * br + 0.30 * cool + (0.22 if skin > 0.03 else 0.0) - 0.35 * dk
    add("itasha_clean", pbr_itasha, sc_itasha_porcelain,
        "高明度清透画面契合航空丝缎痛机漆（高空直射不过曝泛白，保留机背与垂尾立绘通透度）"
        if vehicle_type == "air"
        else "高明度清透画面与冷色调层次契合冰瓷钢琴清漆，既保留角色面部通透度又强化装甲镜面流动高光")

    # 2. Pastel / watercolor gentle itasha
    sc_pastel = 0.48 + 0.55 * br + 0.34 * warm + (0.24 if skin > 0.05 else 0.0) - 0.45 * dk - 0.25 * max(0.0, s - 0.55)
    add("itasha_clean", "ceramic_pastel", sc_pastel,
        "明快柔和粉彩色系适配奶油釉面微光与极浅 AO，避免暗部压脏肤色与柔美笔触")

    # 3. Astral elegance / deep royal blue & gold
    sc_astral = 0.56 + 0.38 * cool + 0.36 * dna["contrast"] + (0.20 if s >= 0.30 else 0.0) + (0.18 if dk >= 0.12 else 0.0)
    add("astral_elegance", "air_itasha_silk" if vehicle_type == "air" else "gloss_metallic", sc_astral,
        "深邃冷色对比与高质感明暗层次适合典雅几何涂装与香槟金细线收边")

    # 4. Racing livery / vivid candy clearcoat
    sc_racing = 0.44 + 0.68 * dna["vivid_ratio"] + 0.48 * pink_red + 0.22 * dna["contrast"]
    add("racing_livery", "candy_clearcoat", sc_racing,
        "高饱和鲜明色彩与强视觉冲击力适配糖果电镀清漆与贯通竞速双条纹，展现超跑级镜面质感")

    # 5. Cyber mecha / anodized titanium (or air_stealth_ram on modern stealth jets)
    sc_cyber = 0.42 + 0.24 * min(edge / 0.22, 1.0) + 0.22 * cool + (0.28 if (0.12 <= s <= 0.36 and v <= 0.58) else 0.0) - 0.38 * br - (0.26 if skin > 0.04 else 0.0)
    add("cyber_mecha", "air_stealth_ram" if vehicle_type == "air" else "anodized_titanium", sc_cyber,
        "中暗冷峻工业色系契合五代机吸波隐身涂层与硬边工业铭文"
        if vehicle_type == "air"
        else "中暗工业冷峻色系与硬朗结构线条契合阳极氧化钛金与硬边多边形分缝，强化机甲工业层次")

    # 6. Stealth black & gold
    sc_stealth = 0.36 + 0.78 * dk + 0.22 * warm - 0.45 * br
    add("stealth_blackgold", "air_stealth_ram" if vehicle_type == "air" else "carbon_stealth", sc_stealth,
        "大面积深暗基调搭配局部高光点缀契合暗夜黑武士与吸波隐身美学，利用口盖光泽反差提升高级感")

    # 7. Splinter camo / tactical satin or air_stealth_ram
    sc_splinter = 0.38 + 0.40 * (1.0 - s) + 0.30 * cool + 0.25 * olive - (0.22 if skin > 0.08 else 0.0)
    add("splinter_camo", "air_stealth_ram" if vehicle_type == "air" else "tactical_satin", sc_splinter,
        "克制低饱和色系适合 4K 逐像素无锯齿碎裂/像素迷彩（如 Su-30SM2 数码迷彩），兼顾清晰蒙皮线与干净质感")

    # 8. Historical realistic / weathered matte or desert dusty
    if olive > 0.32 and warm > 0.48 and v > 0.45:
        sc_hist = 0.42 + 0.60 * olive + 0.40 * (1.0 - s) - (0.28 if skin > 0.05 else 0.0)
        add("historical_realistic", "desert_dusty", sc_hist,
            "低饱和暖砂砾/沙黄色调契合沙尘战损重旧化，突出强 3D AO 阴影与真实战场砂砾棱边磨损")
    else:
        sc_hist = 0.38 + 0.55 * olive + 0.45 * (1.0 - s) - (0.28 if skin > 0.05 else 0.0)
        add("historical_realistic", "weathered_matte", sc_hist,
            "写实军用低饱和色调契合低反光哑光漆与棱边露钢微旧化，保留原版 4K 铆钉焊缝同时去除糊斑")

    # 9. Bare metal ace (boosted for aircraft)
    sc_metal = 0.34 + (0.48 if vehicle_type == "air" else 0.0) + 0.40 * (1.0 - s) + 0.25 * br
    add("bare_metal_ace", "bare_aluminum", sc_metal,
        "高明度低饱和金属感（或空战载具定位）契合拉丝原铝蒙皮分板色差与高可视闪电识别带")

    cands.sort(key=lambda x: -x["score"])
    # Deduplicate by style while keeping top 3 diverse directions
    picked = []
    seen_styles = set()
    for c in cands:
        if c["style"] not in seen_styles or len(picked) < 3:
            if len(picked) < 3 and c["style"] not in seen_styles:
                picked.append(c)
                seen_styles.add(c["style"])
    return picked


def analyze_reference_images(
    image_paths, vehicle_type="ground", style="auto", pbr_preset="auto",
    palette_anchor="auto", decal_only_paths=None, ref_labels=None
):
    """
    Analyze 1..N player reference images and build a complete vehicle skin design blueprint.
    Supports:
      - palette_anchor: "auto" (auto-locks image 1 if multi-image color clash detected) |
                        "all" (blend all --ref images) |
                        1-based index (e.g. "1", "2") or file path to lock one anchor image
      - decal_only_paths: extra images shown on concept board / mapped to vehicle zones
                          without altering the vehicle's base engineering palette
      - ref_labels: optional placement labels corresponding to each image
    """
    ref_paths = [str(Path(p).resolve()) for p in image_paths]
    decal_paths = [str(Path(p).resolve()) for p in (decal_only_paths or [])]
    all_paths = ref_paths + [p for p in decal_paths if p not in ref_paths]
    for p in all_paths:
        if not os.path.isfile(p):
            raise FileNotFoundError(f"Reference image not found: {p}")

    sigs = _analyze_per_image_signatures(all_paths)

    # Determine which image(s) drive the vehicle engineering palette
    explicit_anchors = None
    if palette_anchor and str(palette_anchor).lower() not in ("auto", "all"):
        pa_str = str(palette_anchor).strip()
        if pa_str.isdigit():
            idx = max(1, min(len(all_paths), int(pa_str)))
            explicit_anchors = [idx]
        else:
            pa_res = str(Path(pa_str).resolve())
            matched = [i + 1 for i, p in enumerate(all_paths) if p == pa_res or Path(p).name == pa_str]
            explicit_anchors = matched[:1] if matched else [1]
    elif str(palette_anchor).lower() == "all":
        explicit_anchors = list(range(1, len(ref_paths) + 1))

    # First check multi-image divergence
    pre_conflict = _detect_multi_image_conflict(sigs, anchor_indices=explicit_anchors)
    if explicit_anchors is None:
        if pre_conflict["has_conflict"]:
            # Automatically anchor to Image 1 to prevent muddy / confused base palette
            used_anchor_indices = [1]
        else:
            used_anchor_indices = list(range(1, len(ref_paths) + 1))
    else:
        used_anchor_indices = explicit_anchors

    multi_info = _detect_multi_image_conflict(sigs, anchor_indices=used_anchor_indices)
    palette_paths = [all_paths[i - 1] for i in used_anchor_indices]

    # Attach optional placement labels & role tags per image
    placement_map = []
    for idx, p in enumerate(all_paths, 1):
        lbl = ref_labels[idx - 1] if (ref_labels and idx - 1 < len(ref_labels)) else ""
        is_anchor = idx in used_anchor_indices
        placement_map.append({
            "index": idx,
            "file": Path(p).name,
            "path": p,
            "role": "palette_anchor" if is_anchor else "decal_only",
            "role_cn": "主色调锚定 + 贴图" if is_anchor else "局部贴图（自动边缘融色）",
            "zone_label": lbl,
            "dominant_hex": sigs[idx - 1]["dominant_hex"],
            "temp_cn": sigs[idx - 1]["temp_cn"],
        })

    rgb_flat, edge_density = _sample_images(palette_paths)
    clusters = _extract_lab_clusters(rgb_flat, k=10)
    dna = _compute_visual_dna(rgb_flat, clusters, edge_density)
    palette_roles, wheel_palette = _assign_engineering_palette(clusters, dna)
    top3 = _recommend_style_candidates(dna, vehicle_type=vehicle_type)

    # Resolve final selected style x PBR (auto or user-specified override)
    if style == "auto" and pbr_preset == "auto":
        sel_style = top3[0]["style"]
        sel_pbr = top3[0]["pbr_preset"]
        mode = "auto_from_image"
    elif style == "auto" and pbr_preset != "auto":
        sel_style = top3[0]["style"]
        sel_pbr = pbr_preset
        mode = "image_style_with_custom_pbr"
    elif style != "auto" and pbr_preset == "auto":
        sel_style, _, sel_pbr, _ = resolve_style_combo(style, None, vehicle_type=vehicle_type)
        mode = "custom_style_with_recommended_pbr"
    else:
        sel_style, _, sel_pbr, _ = resolve_style_combo(style, pbr_preset, vehicle_type=vehicle_type)
        mode = "image_palette_with_custom_combo"

    style_cfg = LIVERY_STYLES[sel_style]
    pbr_cfg = dict(PBR_PRESETS[sel_pbr])
    # Calibrate edge highlight color directly from the player's image trim_highlight
    trim_rgb = palette_roles[4]["rgb"]
    pbr_cfg["edge_col"] = [round(c / 255.0, 3) for c in trim_rgb]

    blueprint = {
        "mode": mode,
        "vehicle_type": vehicle_type,
        "reference_images": all_paths,
        "palette_anchor_images": palette_paths,
        "decal_only_images": [p for p in all_paths if p not in palette_paths],
        "placement_map": placement_map,
        "multi_image_analysis": multi_info,
        "visual_dna": dna,
        "selected": {
            "style": sel_style,
            "style_label": style_cfg["label"],
            "pbr_preset": sel_pbr,
            "pbr_label": pbr_cfg["label"],
            "reason": top3[0]["reason"] if sel_style == top3[0]["style"] else style_cfg["desc"],
        },
        "recommended_options": top3,
        "palette_roles": palette_roles,
        "wheel_palette": wheel_palette,
        "zone_plan": style_cfg.get("air_notes", style_cfg["notes"]) if vehicle_type == "air" else style_cfg["notes"],
        "pbr_calibrated": {
            "preset_id": sel_pbr,
            "base": list(pbr_cfg["base"]),
            "accent": list(pbr_cfg["accent"]),
            "dark": list(pbr_cfg["dark"]),
            "art": list(pbr_cfg["art"]),
            "metal": list(pbr_cfg["metal"]),
            "hub": list(pbr_cfg["hub"]),
            "rubber": list(pbr_cfg["rubber"]),
            "wood": list(pbr_cfg["wood"]),
            "ao_base": pbr_cfg["ao_base"],
            "ao_art": pbr_cfg["ao_art"],
            "gamma": pbr_cfg["gamma"],
            "edge_strength": pbr_cfg["edge_strength"],
            "edge_col": pbr_cfg["edge_col"],
        },
        "raw_clusters_top6": clusters[:6],
    }
    return blueprint


def main():
    ap = argparse.ArgumentParser(description="Analyze player reference image(s) to derive vehicle skin style & color blueprint.")
    ap.add_argument("--ref", nargs="+", required=True, help="One or more player reference images")
    ap.add_argument("--decal-only", nargs="*", default=None,
                    help="Extra reference image(s) used only for local decals (excluded from base palette clustering)")
    ap.add_argument("--palette-anchor", default="auto",
                    help="'auto' (default: auto-lock image 1 if color clash detected), 'all', or 1-based image index / filename")
    ap.add_argument("--ref-labels", nargs="*", default=None,
                    help="Optional placement zone labels matching each image (e.g. '车体左面' '车尾引擎盖')")
    ap.add_argument("--vehicle-type", default="ground", choices=["ground", "air"])
    ap.add_argument("--style", default="auto", choices=["auto"] + list(LIVERY_STYLES.keys()),
                    help="'auto' infers style from image DNA, or pass one of the 8 livery styles")
    ap.add_argument("--pbr-preset", default="auto", choices=["auto"] + list(PBR_PRESETS.keys()),
                    help="'auto' infers PBR from image DNA, or pass one of the 12 PBR presets")
    ap.add_argument("--out-json", default=None, help="Optional path to save design_blueprint.json")
    ap.add_argument("--json", action="store_true", help="Print full JSON to stdout")
    args = ap.parse_args()

    bp = analyze_reference_images(
        args.ref, args.vehicle_type, args.style, args.pbr_preset,
        palette_anchor=args.palette_anchor,
        decal_only_paths=args.decal_only,
        ref_labels=args.ref_labels,
    )
    if args.out_json:
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(json.dumps(bp, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(bp, ensure_ascii=False, indent=2))
        return

    dna = bp["visual_dna"]
    sel = bp["selected"]
    mi = bp["multi_image_analysis"]
    print(f"IMAGE-DRIVEN DESIGN BLUEPRINT :: mode={bp['mode']}")
    if mi["image_count"] > 1:
        tag = "COLOR_CONFLICT_PROTECTED" if mi["has_conflict"] else "MULTI_IMAGE_HARMONIZED"
        print(f"  多图定调策略 [{tag}]: {mi['strategy_cn']}")
        for pm in bp["placement_map"]:
            z = f" -> {pm['zone_label']}" if pm["zone_label"] else ""
            print(f"    - [图{pm['index']}] {pm['file']} ({pm['dominant_hex']} {pm['temp_cn']}) [{pm['role_cn']}]{z}")
    print(f"  视觉 DNA   : {dna['summary_cn']} (V={dna['mean_brightness']}, S={dna['mean_saturation']}, dark={dna['dark_ratio']}, bright={dna['bright_ratio']})")
    print(f"  主推荐方案 : {sel['style']} ({sel['style_label']}) x {sel['pbr_preset']} ({sel['pbr_label']})")
    print(f"  设计依据   : {sel['reason']}")
    print("  整车 5 角色工程色板:")
    for r in bp["palette_roles"]:
        print(f"    - {r['label']:8s} ({int(r['ratio']*100):2d}%): {r['hex']}  RGB={r['rgb']}")
    print("  备选风格方案 (Top-3):")
    for idx, opt in enumerate(bp["recommended_options"], 1):
        print(f"    [{idx}] {opt['style']} x {opt['pbr_preset']} ({opt['style_label']} / {opt['pbr_label']}) score={opt['score']}")
    if args.out_json:
        print(f"  蓝图已保存 : {args.out_json}")


if __name__ == "__main__":
    main()
