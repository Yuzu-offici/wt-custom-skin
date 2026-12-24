"""
Universal Image-Driven War Thunder Custom Skin Concept Board Generator (make_concept_board.py).

Accepts 1..N player reference images, analyzes their perceptual visual DNA via
analyze_ref_style.py, derives a vehicle-ready 5-role engineering palette + 4-layer
wheel palette + Top-3 recommended (Style x PBR) designs, renders a 1920x1080
concept board PNG for user approval, and saves a matching `*_blueprint.json` for
downstream Blender 3D baking and PBR _n.dds synthesis.

Usage:
  python make_concept_board.py --list-styles
  python make_concept_board.py --ref artwork.jpg --out concept_board.png
  python make_concept_board.py --ref front.jpg side.jpg --style auto --pbr-preset auto --out board.png
  python make_concept_board.py --ref artwork.jpg --style cyber_mecha --pbr-preset gloss_porcelain --out board.png
"""

import argparse
import json
import os
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wt_skin_toolkit import LIVERY_STYLES, PBR_PRESETS
from analyze_ref_style import analyze_reference_images


def load_font(size, bold=False, mono=False):
    if mono:
        cands = [r"C:\Windows\Fonts\bahnschrift.ttf", r"C:\Windows\Fonts\consolab.ttf", r"C:\Windows\Fonts\arialbd.ttf"]
    else:
        cands = [
            r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            "/System/Library/Fonts/PingFang.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
    for fp in cands:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def paste_fit(canvas, img, box):
    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    rw, rh = img.size
    sc = min(bw / rw, bh / rh)
    nw, nh = max(1, int(rw * sc)), max(1, int(rh * sc))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas.paste(resized, (x0 + (bw - nw) // 2, y0 + (bh - nh) // 2))


def paste_ref_collage(canvas, ref_paths, box, placement_map=None):
    """Display 1..4 player reference images cleanly inside the left hero card with optional zone badges."""
    x0, y0, x1, y1 = box
    imgs = [Image.open(p).convert("RGB") for p in ref_paths[:4]]
    n = len(imgs)
    gap = 10
    slots = []
    if n == 1:
        slots = [box]
    elif n == 2:
        avg_ar = sum(im.size[0] / max(im.size[1], 1) for im in imgs) / 2.0
        if avg_ar < 1.05:
            mid_x = (x0 + x1) // 2
            slots = [(x0, y0, mid_x - gap // 2, y1), (mid_x + gap // 2, y0, x1, y1)]
        else:
            mid_y = (y0 + y1) // 2
            slots = [(x0, y0, x1, mid_y - gap // 2), (x0, mid_y + gap // 2, x1, y1)]
    else:
        mid_x = (x0 + x1) // 2
        mid_y = (y0 + y1) // 2
        slots = [
            (x0, y0, mid_x - gap // 2, mid_y - gap // 2),
            (mid_x + gap // 2, y0, x1, mid_y - gap // 2),
            (x0, mid_y + gap // 2, mid_x - gap // 2, y1),
            (mid_x + gap // 2, mid_y + gap // 2, x1, y1),
        ]

    d = ImageDraw.Draw(canvas)
    f_badge = load_font(12, bold=True)
    for idx, (im, sl) in enumerate(zip(imgs, slots)):
        paste_fit(canvas, im, sl)
        if placement_map and idx < len(placement_map) and (n > 1 or placement_map[idx].get("zone_label")):
            pm = placement_map[idx]
            role_short = "主色调" if pm["role"] == "palette_anchor" else "仅贴图"
            z_lbl = pm.get("zone_label") or ""
            tag = f"图{pm['index']}·{role_short}" + (f" → {z_lbl}" if z_lbl else "")
            bx0, by0 = sl[0] + 6, sl[1] + 6
            tw = min(sl[2] - sl[0] - 12, max(90, len(tag) * 12 + 16))
            col_bg = (22, 46, 78, 228) if pm["role"] == "palette_anchor" else (32, 36, 48, 222)
            col_ol = (88, 178, 255, 220) if pm["role"] == "palette_anchor" else (140, 155, 175, 190)
            d.rounded_rectangle([bx0, by0, bx0 + tw, by0 + 24], radius=5, fill=col_bg, outline=col_ol, width=1)
            d.text((bx0 + 7, by0 + 4), tag[:24], font=f_badge, fill=(242, 248, 255, 255))


def main():
    ap = argparse.ArgumentParser(description="Generate an image-driven 1920x1080 custom skin concept board.")
    ap.add_argument("--list-styles", action="store_true", help="List available livery styles and PBR presets")
    ap.add_argument("--ref", nargs="+", default=None, help="One or more player reference images")
    ap.add_argument("--decal-only", nargs="*", default=None,
                    help="Extra reference image(s) used only for local decals (excluded from base palette)")
    ap.add_argument("--palette-anchor", default="auto",
                    help="'auto' (locks image 1 on multi-image color clash), 'all', or 1-based index / filename")
    ap.add_argument("--ref-labels", nargs="*", default=None,
                    help="Optional placement zone labels matching each reference image")
    ap.add_argument("--out", default=None, help="Output PNG path")
    ap.add_argument("--out-json", default=None, help="Optional blueprint JSON path (defaults next to --out)")
    ap.add_argument("--vehicle-type", default="ground", choices=["ground", "air"])
    ap.add_argument("--title", default="WAR THUNDER CUSTOM SKIN // IMAGE-DRIVEN CONCEPT")
    ap.add_argument("--subtitle", default=None)
    ap.add_argument("--style", default="auto", choices=["auto"] + list(LIVERY_STYLES.keys()),
                    help="'auto' infers style from image DNA, or specify one of 8 livery styles")
    ap.add_argument("--pbr-preset", default="auto", choices=["auto"] + list(PBR_PRESETS.keys()),
                    help="'auto' infers PBR finish from image DNA, or specify one of 12 PBR presets")
    ap.add_argument("--vehicle-img", default=None, help="Optional side-view or 4-view render from prep_wt_vehicle.py")
    ap.add_argument("--notes", nargs="*", default=None, help="Optional 4 zone notes overriding style defaults")
    args = ap.parse_args()

    if args.list_styles:
        print("Mode: --style auto --pbr-preset auto (默认：以玩家图片自动反推整车风格与工程配色)")
        print(f"\nLivery Styles ({len(LIVERY_STYLES)}):")
        for k, v in LIVERY_STYLES.items():
            print(f"  - {k:22s} [{v['label']}] -> 默认 PBR: {v['recommended_pbr']}")
        print(f"\nPBR Presets ({len(PBR_PRESETS)}):")
        for k, v in PBR_PRESETS.items():
            print(f"  - {k:20s} [{v['label']}] base R={int(v['base'][0])}, B={int(v['base'][1])}")
        return

    if not args.ref or not args.out:
        ap.error("--ref and --out are required unless --list-styles is specified.")

    bp = analyze_reference_images(
        args.ref, args.vehicle_type, args.style, args.pbr_preset,
        palette_anchor=args.palette_anchor,
        decal_only_paths=args.decal_only,
        ref_labels=args.ref_labels,
    )
    out_json = args.out_json or str(Path(args.out).with_name(Path(args.out).stem + "_blueprint.json"))
    Path(out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(out_json).write_text(json.dumps(bp, ensure_ascii=False, indent=2), encoding="utf-8")

    sel = bp["selected"]
    dna = bp["visual_dna"]
    mi = bp.get("multi_image_analysis", {})
    all_refs = bp.get("reference_images", args.ref)
    roles = bp["palette_roles"]
    wheel = bp["wheel_palette"]
    pbr = bp["pbr_calibrated"]
    notes = args.notes if args.notes else bp["zone_plan"]
    subtitle = args.subtitle or f"图像 DNA：{dna['summary_cn']}  ·  主推：{sel['style_label']} × {sel['pbr_label']}"

    W, H = 1920, 1080
    C_BG = (15, 21, 33)
    C_CARD = (22, 30, 45)
    C_TEXT = (237, 243, 248)
    C_MUTED = (176, 194, 212)
    C_ACCENT = tuple(roles[3]["rgb"])

    canvas = Image.new('RGBA', (W, H), (*C_BG, 255))
    glow = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([500, -180, 1840, 620], fill=(*C_ACCENT, 36))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=110))
    canvas.alpha_composite(glow, (0, 0))
    d = ImageDraw.Draw(canvas)

    # 顶栏
    d.rectangle([0, 0, W, 88], fill=(12, 18, 29, 248))
    d.rectangle([0, 85, W, 88], fill=(*C_ACCENT, 225))
    d.text((40, 14), args.title, font=load_font(30, bold=True), fill=(*C_TEXT, 255))
    d.text((40, 54), subtitle, font=load_font(15, bold=False), fill=(*C_MUTED, 238))
    badge = f"{sel['style']} × {sel['pbr_preset']}"
    d.rounded_rectangle([W - 445, 22, W - 36, 66], radius=8, fill=(24, 34, 52, 240), outline=(*C_ACCENT, 190), width=1)
    d.text((W - 430, 34), badge, font=load_font(15, mono=True), fill=(*C_TEXT, 248))

    # 左上：玩家参考图卡片（支持 1-4 图拼排 + 部位/主色调标签）
    cx0, cy0, cx1, cy1 = 40, 110, 470, 628
    d.rounded_rectangle([cx0, cy0, cx1, cy1], radius=12, fill=(*C_CARD, 245), outline=(*C_ACCENT, 150), width=2)
    if len(all_refs) > 1:
        a_list = ",".join(str(i) for i in mi.get("anchor_indices", [1]))
        ref_tag = f"01  玩家参考图（{len(all_refs)} 张 · 主色调=图{a_list}）"
    else:
        ref_tag = "01  玩家参考图（视觉设计源）"
    d.text((cx0 + 18, cy0 + 14), ref_tag, font=load_font(17, bold=True), fill=(*C_TEXT, 255))
    paste_ref_collage(canvas, all_refs, (cx0 + 16, cy0 + 48, cx1 - 16, cy1 - 16), placement_map=bp.get("placement_map"))
    d = ImageDraw.Draw(canvas)

    # 左下：图像推理的 Top-3 可选方案 + 轮毂配色 + PBR 参数
    px0, py0, px1, py1 = 40, 646, 470, 1044
    d.rounded_rectangle([px0, py0, px1, py1], radius=12, fill=(*C_CARD, 245), outline=(*C_ACCENT, 150), width=2)
    d.text((px0 + 18, py0 + 14), "02  以图推演：推荐风格与材质（可任选）", font=load_font(17, bold=True), fill=(*C_TEXT, 255))

    y_cur = py0 + 48
    opt_tags = ["推荐 A", "备选 B", "备选 C"]
    for idx, opt in enumerate(bp["recommended_options"][:3]):
        is_sel = (opt["style"] == sel["style"] and opt["pbr_preset"] == sel["pbr_preset"])
        outline_col = (*C_ACCENT, 220) if is_sel else (48, 64, 88, 220)
        d.rounded_rectangle([px0 + 16, y_cur, px1 - 16, y_cur + 58], radius=8, fill=(16, 22, 34, 255), outline=outline_col, width=1)
        tag = f"[{opt_tags[idx]}] {opt['style_label']}"
        d.text((px0 + 26, y_cur + 8), tag, font=load_font(14, bold=True), fill=(*C_TEXT, 255))
        d.text((px0 + 26, y_cur + 32), f"{opt['style']} × {opt['pbr_preset']}（{opt['pbr_label']}）", font=load_font(12, mono=False), fill=(*C_MUTED, 235))
        y_cur += 66

    # 轮毂 4 层配色条
    d.text((px0 + 18, y_cur + 6), "轮组自动配色（胎 / 盘 / 外唇 / 轴盖）", font=load_font(14, bold=True), fill=(*C_TEXT, 245))
    wy = y_cur + 32
    w_items = [
        ("胎胶", wheel["tire_rubber"]),
        ("轮盘", wheel["hub_disc"]),
        ("外唇", wheel["rim_lip"]),
        ("轴盖", wheel["hub_center"]),
    ]
    ww = (px1 - px0 - 32 - 3 * 8) // 4
    for i, (wnm, wobj) in enumerate(w_items):
        wx = px0 + 16 + i * (ww + 8)
        d.rounded_rectangle([wx, wy, wx + ww, wy + 52], radius=6, fill=(16, 22, 34, 255), outline=(48, 64, 88, 210), width=1)
        d.rounded_rectangle([wx + 8, wy + 8, wx + 28, wy + 28], radius=4, fill=(*wobj["rgb"], 255), outline=(210, 225, 240, 160), width=1)
        d.text((wx + 34, wy + 9), wnm, font=load_font(12, bold=True), fill=(*C_TEXT, 250))
        d.text((wx + 8, wy + 33), wobj["hex"], font=load_font(11, mono=True), fill=(*C_MUTED, 230))

    # PBR 简表
    py_pbr = wy + 64
    pbr_line = f"PBR 主甲 R={int(pbr['base'][0])}/B={int(pbr['base'][1])} · 立绘 R={int(pbr['art'][0])} · 金属 R={int(pbr['metal'][0])}/B={int(pbr['metal'][1])} · 胎 R={int(pbr['rubber'][0])}"
    d.text((px0 + 18, py_pbr), pbr_line, font=load_font(12, mono=False), fill=(*C_MUTED, 230))

    # 右上：5 大整车工程色板（CIELAB 智能角色分配，避免肤色主甲；多图色差时展示锚定提示）
    sx0, sy0, sx1, sy1 = 496, 110, 1880, 310
    d.rounded_rectangle([sx0, sy0, sx1, sy1], radius=12, fill=(*C_CARD, 245), outline=(*C_ACCENT, 150), width=2)
    title_03 = f"03  以图派生：整车 5 角色工程配色方案（CIELAB 语义分配 · {dna['summary_cn']}）"
    if mi.get("has_conflict"):
        a_str = ",".join(str(i) for i in mi.get("anchor_indices", [1]))
        title_03 += f"  [已锚定图{a_str}防色差紊乱]"
    d.text((sx0 + 22, sy0 + 14), title_03, font=load_font(17, bold=True), fill=(*C_TEXT, 255))

    bar_x, bar_y, bar_w, bar_h = sx0 + 22, sy0 + 54, (sx1 - sx0 - 44), 24
    cur_x = bar_x
    for idx, r in enumerate(roles):
        w_seg = (bar_x + bar_w - cur_x) if idx == len(roles) - 1 else int(bar_w * r["ratio"])
        d.rectangle([cur_x, bar_y, cur_x + w_seg, bar_y + bar_h], fill=(*r["rgb"], 255))
        cur_x += w_seg
    d.rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + bar_h], outline=(220, 235, 248, 175), width=1)

    cw = (sx1 - sx0 - 44 - 4 * 16) // 5
    for i, r in enumerate(roles):
        bx = sx0 + 22 + i * (cw + 16)
        by = sy0 + 92
        d.rounded_rectangle([bx, by, bx + cw, by + 90], radius=8, fill=(16, 22, 34, 255), outline=(46, 62, 86, 220), width=1)
        d.rounded_rectangle([bx + 12, by + 12, bx + 56, by + 56], radius=6, fill=(*r["rgb"], 255), outline=(225, 240, 250, 170), width=1)
        d.text((bx + 68, by + 12), f"{r['label']} {int(round(r['ratio']*100))}%", font=load_font(14, bold=True), fill=(*C_TEXT, 255))
        d.text((bx + 68, by + 38), r["hex"], font=load_font(15, mono=True), fill=(*C_MUTED, 240))
        d.text((bx + 12, by + 64), f"RGB({r['rgb'][0]}, {r['rgb'][1]}, {r['rgb'][2]})", font=load_font(11, mono=True), fill=(*C_MUTED, 200))

    # 右下：载具实车视图 + 四部位构图规划
    vx0, vy0, vx1, vy1 = 496, 330, 1880, 1044
    d.rounded_rectangle([vx0, vy0, vx1, vy1], radius=12, fill=(*C_CARD, 245), outline=(*C_ACCENT, 150), width=2)
    d.text((vx0 + 22, vy0 + 14), f"04  当前锁定方案：{sel['style_label']} × {sel['pbr_label']}（可回复选 A/B/C 或自由混搭）", font=load_font(18, bold=True), fill=(*C_TEXT, 255))

    img_box = (vx0 + 22, vy0 + 54, vx1 - 22, vy0 + 478)
    d.rounded_rectangle(img_box, radius=10, fill=(15, 21, 33, 255), outline=(44, 58, 82, 220), width=1)
    if args.vehicle_img and os.path.isfile(args.vehicle_img):
        vim = Image.open(args.vehicle_img).convert('RGB')
        paste_fit(canvas, vim, (img_box[0] + 10, img_box[1] + 10, img_box[2] - 10, img_box[3] - 10))
        d = ImageDraw.Draw(canvas)
    else:
        d.text((img_box[0] + 40, img_box[1] + 180),
               "提示：运行 prep_wt_vehicle.py 后传入 --vehicle-img raw_4view.png 可自动嵌入目标载具真实 3D 视图",
               font=load_font(20), fill=(*C_MUTED, 215))
        d.text((img_box[0] + 40, img_box[1] + 220),
               f"自动推演依据：{sel['reason']}",
               font=load_font(16), fill=(*C_TEXT, 225))

    zw = (vx1 - vx0 - 44 - 3 * 16) // 4
    zy0, zy1 = vy0 + 498, vy1 - 22
    zone_titles = (
        ["A · 机背与双主翼", "B · 双垂尾与进气道", "C · 机腹与雷达罩", "D · 挂载与机械保护"]
        if args.vehicle_type == "air"
        else ["A · 车体首上", "B · 左右侧甲", "C · 炮塔与武器", "D · 车尾与轮组"]
    )
    for i in range(4):
        zx0 = vx0 + 22 + i * (zw + 16)
        zx1 = zx0 + zw
        col_top = tuple(roles[min(i, len(roles) - 1)]["rgb"])
        d.rounded_rectangle([zx0, zy0, zx1, zy1], radius=10, fill=(16, 22, 34, 255), outline=(46, 62, 86, 220), width=1)
        d.rectangle([zx0 + 1, zy0 + 1, zx1 - 1, zy0 + 7], fill=(*col_top, 235))
        d.text((zx0 + 14, zy0 + 18), zone_titles[i], font=load_font(16, bold=True), fill=(*C_TEXT, 255))
        note = notes[i] if i < len(notes) else ""
        y_line = zy0 + 54
        for start in range(0, len(note), 17):
            d.text((zx0 + 14, y_line), note[start:start + 17], font=load_font(14), fill=(*C_MUTED, 235))
            y_line += 26

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    canvas.convert('RGB').save(args.out)
    print(f"CONCEPT_BOARD_SAVED: {args.out} ({sel['style']} x {sel['pbr_preset']})")
    print(f"BLUEPRINT_JSON_SAVED: {out_json}")


if __name__ == "__main__":
    main()
