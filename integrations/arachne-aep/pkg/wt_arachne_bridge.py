#!/usr/bin/env python3
"""
Arachne AEP 1 JSON-RPC 2.0 External Process Bridge for wt-custom-skin.
Licensed under the Apache License, Version 2.0.

Connects Arachne 0.4.0 AEP 1 commands (`rpc` and `render.external`) to the local
wt-custom-skin Python/Blender toolchain without modifying Arachne source code.
"""

import base64
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _locate_wtcs_scripts():
    """Locate wt-custom-skin/skills/wt-custom-skin/scripts without hardcoded personal paths."""
    candidates = []
    env_dir = os.environ.get("WT_CUSTOM_SKIN_SCRIPTS")
    if env_dir:
        candidates.append(Path(env_dir))
    env_root = os.environ.get("WT_CUSTOM_SKIN_ROOT")
    if env_root:
        candidates.append(Path(env_root) / "skills" / "wt-custom-skin" / "scripts")

    # Relative to repo layout if running directly from source tree
    here = Path(__file__).resolve().parent
    candidates.append(here.parents[1] / "skills" / "wt-custom-skin" / "scripts")

    # Standard installed Antigravity plugin locations
    home = Path.home()
    candidates.append(home / ".gemini" / "config" / "plugins" / "wt-custom-skin" / "skills" / "wt-custom-skin" / "scripts")
    candidates.append(home / ".gemini" / "config" / "skills" / "wt-custom-skin" / "scripts")

    for cand in candidates:
        if cand.is_dir() and (cand / "wt_skin_toolkit.py").is_file():
            return str(cand)
    raise RuntimeError(
        "未找到 wt-custom-skin 脚本目录。请先运行 wt-custom-skin 的 install.ps1，"
        "或在启动 Arachne 前设置环境变量 WT_CUSTOM_SKIN_SCRIPTS。"
    )


def _ensure_scripts_on_path():
    sdir = _locate_wtcs_scripts()
    if sdir not in sys.path:
        sys.path.insert(0, sdir)
    return sdir


# Four finish tiers aligned with Arachne War Thunder Livery Workflow Section 4
_FINISH_TIER_DELTA = {
    "brand_new":        {"rough_delta": -0.06, "metal_scale": 1.00, "label": "纯新（极低粗糙度、平坦表面）"},
    "fresh_paint":      {"rough_delta":  0.00, "metal_scale": 1.00, "label": "新漆（保留铆钉与结构纹理）"},
    "light_wear":       {"rough_delta": +0.08, "metal_scale": 0.92, "label": "轻微使用感（略哑、保留微磨损）"},
    "native_weathered": {"rough_delta": +0.16, "metal_scale": 0.85, "label": "保留原版做旧（高哑光实战质感）"},
}


def _rgb_to_hex(rgb_float):
    r = max(0, min(255, int(round(float(rgb_float[0]) * 255.0))))
    g = max(0, min(255, int(round(float(rgb_float[1]) * 255.0))))
    b = max(0, min(255, int(round(float(rgb_float[2]) * 255.0))))
    return f"#{r:02x}{g:02x}{b:02x}"


def _cmd_lookup_unit(params):
    _ensure_scripts_on_path()
    import wt_unit_lookup as ul

    args = params.get("args") or {}
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("请输入要查询的载具名称或 ID（如 苏-39、96B、T-80UD）。")
    vtype = str(args.get("vehicle-type") or args.get("vehicle_type") or "all").strip().lower()
    if vtype == "all":
        vtype = None

    idx = ul.build_or_load_index()
    hits = ul.find_units(query, idx, vehicle_type=vtype, limit=8)
    if not hits:
        return {"ok": False, "query": query, "count": 0, "candidates": [], "summary": f"未找到与“{query}”匹配的载具。"}

    top = hits[0]
    detail = ul.resolve_unit_details(top["id"], index=idx)
    lines = [
        f"最佳匹配：{detail['unit_id']}（{detail['shop_en']} / {detail['shop_zh']}）",
        f"类型：{detail['type']} | 国家：{detail['nation'] or '未知'} | 模型：{detail['model_name'] or '未解析'}",
        f"本地模板：{detail['template_blk'] or '尚未在 UserSkins 中生成模板'}",
    ]
    if len(hits) > 1:
        alts = "，".join(f"{h['id']}({h['shop_zh'] or h['shop_en']})" for h in hits[1:5])
        lines.append(f"其他候选：{alts}")
    return {
        "ok": True,
        "query": query,
        "best": detail,
        "candidates": [
            {"id": h["id"], "type": h["type"], "nation": h["nation"], "en": h["shop_en"], "zh": h["shop_zh"]}
            for h in hits[:8]
        ],
        "summary": "\n".join(lines),
    }


def _cmd_pbr_preset(params):
    _ensure_scripts_on_path()
    import wt_skin_toolkit as tk

    args = params.get("args") or {}
    slots = params.get("slots") or []
    slot_name = str(args.get("slot") or "").strip()
    preset_id = str(args.get("preset") or "air_itasha_silk").strip()
    finish_tier = str(args.get("finish-tier") or args.get("finish_tier") or "fresh_paint").strip()
    zone = str(args.get("zone") or "base").strip()
    layer_filter = str(args.get("layer-filter") or args.get("layer_filter") or "").strip().lower()

    if preset_id not in tk.PBR_PRESETS:
        raise ValueError(f"未知 PBR 预设：{preset_id}")
    if finish_tier not in _FINISH_TIER_DELTA:
        raise ValueError(f"未知漆面档位：{finish_tier}")

    preset = tk.PBR_PRESETS[preset_id]
    pair = preset.get(zone) or preset.get("base") or (135, 0)
    r_gloss_u8, b_metal_u8 = float(pair[0]), float(pair[1])

    # War Thunder _n.R is inverse roughness (glossiness): roughness = 1 - R/255
    tier = _FINISH_TIER_DELTA[finish_tier]
    target_roughness = round(max(0.04, min(0.98, (1.0 - r_gloss_u8 / 255.0) + tier["rough_delta"])), 4)
    target_metallic = round(max(0.0, min(1.0, (b_metal_u8 / 255.0) * tier["metal_scale"])), 4)

    target_slot = None
    for s in slots:
        if s.get("name") == slot_name:
            target_slot = s
            break
    if target_slot is None and not slot_name and len(slots) == 1:
        target_slot = slots[0]
        slot_name = target_slot.get("name", "")
    if target_slot is None:
        avail = [s.get("name", "") for s in slots]
        raise ValueError(f"未找到材质槽“{slot_name}”。当前工程可用材质槽：{', '.join(avail) or '(无)'}")

    edits = []
    skipped = []
    for layer in target_slot.get("layers") or []:
        lid = layer.get("id")
        lname = str(layer.get("name") or "")
        if not lid or layer.get("locked") or layer.get("kind") != "fill":
            continue
        if layer_filter and layer_filter not in lname.lower():
            continue
        channels = layer.get("channels") or {}
        mapped = set(layer.get("mapped") or [])
        edit = {"slot": slot_name, "id": lid}
        changed = False
        if channels.get("roughness") and "roughness" not in mapped:
            edit["roughness"] = target_roughness
            changed = True
        if channels.get("metallic") and "metallic" not in mapped:
            edit["metallic"] = target_metallic
            changed = True
        if changed:
            edits.append(edit)
        else:
            skipped.append(lname or lid)

    if len(edits) > 128:
        edits = edits[:128]

    summary = (
        f"材质槽：{slot_name} | 预设：{preset['label']} ({preset_id}) | 区域：{zone}\n"
        f"漆面档位：{tier['label']}\n"
        f"目标通道：roughness={target_roughness} (对应战雷 _n.R≈{int(round((1.0 - target_roughness) * 255))}), "
        f"metallic={target_metallic} (对应战雷 _n.B≈{int(round(target_metallic * 255))})\n"
        f"匹配可写填充层：{len(edits)} 个（跳过贴图绑定/锁定层 {len(skipped)} 个）"
    )
    if not edits:
        return {
            "preset": preset_id,
            "finish_tier": finish_tier,
            "roughness": target_roughness,
            "metallic": target_metallic,
            "matched_layers": 0,
            "summary": summary + "\n提示：该材质槽下没有可直接写入数值的未锁定填充层。",
        }

    return {
        "preset": preset_id,
        "finish_tier": finish_tier,
        "roughness": target_roughness,
        "metallic": target_metallic,
        "matched_layers": len(edits),
        "edits": edits,
        "summary": summary,
    }


def _cmd_analyze_ref(params):
    _ensure_scripts_on_path()
    import analyze_ref_style as ars

    args = params.get("args") or {}
    ref_obj = args.get("reference")
    if not isinstance(ref_obj, dict) or not ref_obj.get("data"):
        raise ValueError("请上传一张参考图（PNG/JPG/WEBP，≤4 MiB）。")

    raw_bytes = base64.b64decode(ref_obj["data"])
    ext = os.path.splitext(str(ref_obj.get("name") or "ref.png"))[1] or ".png"
    with tempfile.TemporaryDirectory(prefix="wtcs_ref_") as td:
        img_path = os.path.join(td, "reference" + ext)
        Path(img_path).write_bytes(raw_bytes)
        bp = ars.analyze_reference_images([img_path], style="auto", pbr_preset="auto")

    sel = bp.get("selected") or {}
    roles = bp.get("palette_roles") or []
    hex_pal = {r.get("role", f"role_{i}"): r.get("hex", "#2b303a") for i, r in enumerate(roles)}
    base_hex = hex_pal.get("primary_base") or (roles[0].get("hex") if roles else "#2b303a")

    result = {
        "recommended_style": sel.get("style"),
        "recommended_pbr": sel.get("pbr_preset"),
        "palette_hex": hex_pal,
        "proposals": [
            {
                "label": p.get("option") or p.get("label"),
                "style": p.get("style"),
                "pbr": p.get("pbr_preset"),
                "reason": p.get("reason", ""),
            }
            for p in (bp.get("recommended_options") or [])[:3]
        ],
    }

    lines = [
        f"推荐风格：{sel.get('style')}（{sel.get('style_label', '')}） × PBR：{sel.get('pbr_preset')}（{sel.get('pbr_label', '')}）",
        "5 色工程色板：" + " / ".join(f"{k}={v}" for k, v in hex_pal.items()),
    ]
    if sel.get("reason"):
        lines.append(f"依据：{sel['reason']}")

    slot_name = str(args.get("slot") or "").strip()
    if (args.get("apply-color") or args.get("apply_color")) and slot_name:
        edits = []
        for s in params.get("slots") or []:
            if s.get("name") != slot_name:
                continue
            for layer in s.get("layers") or []:
                if layer.get("kind") == "fill" and not layer.get("locked"):
                    ch = layer.get("channels") or {}
                    mapped = set(layer.get("mapped") or [])
                    if ch.get("color") and "color" not in mapped:
                        edits.append({"slot": slot_name, "id": layer["id"], "color": base_hex})
                        break
        if edits:
            result["edits"] = edits
            lines.append(f"已生成底漆填色修改：{slot_name} -> {base_hex}")
        else:
            lines.append(f"未在材质槽“{slot_name}”找到可写颜色填充层，仅返回分析色板。")

    result["summary"] = "\n".join(lines)
    return result


def _cmd_verify_skin(params):
    _ensure_scripts_on_path()
    import wt_skin_toolkit as tk

    args = params.get("args") or {}
    skin_path = str(args.get("skin-path") or args.get("skin_path") or "").strip()
    unit_id = str(args.get("unit-id") or args.get("unit_id") or "").strip() or None
    compare_dir = str(args.get("compare-dir") or args.get("compare_dir") or "").strip() or None
    if not skin_path:
        raise ValueError("请提供待检涂装目录、.blk 或 .zip 的绝对路径。")

    res = tk.verify_skin_delivery(skin_path, strict_case=True, unit_id=unit_id)
    lines = [
        f"校验结论：{res['verdict'].upper()}（来源={res.get('source_type')}，BLK={res.get('blk_count',0)}，DDS={res.get('dds_count',0)}，TGA={res.get('tga_count',0)}）",
        f"错误：{len(res['errors'])} 条 | 提醒：{len(res['warnings'])} 条",
    ]
    for e in res["errors"][:10]:
        lines.append(f"  [ERR] {e}")
    for w in res["warnings"][:10]:
        lines.append(f"  [WARN] {w}")

    parity = None
    if compare_dir:
        res2 = tk.verify_skin_delivery(compare_dir, strict_case=True, unit_id=unit_id)
        m1 = res.get("sha256_manifest") or {}
        m2 = res2.get("sha256_manifest") or {}
        k1 = {os.path.basename(k): v["sha256"] for k, v in m1.items()}
        k2 = {os.path.basename(k): v["sha256"] for k, v in m2.items()}
        only1 = sorted(set(k1) - set(k2))
        only2 = sorted(set(k2) - set(k1))
        diff = sorted(k for k in (set(k1) & set(k2)) if k1[k] != k2[k])
        matched = (res["verdict"] == "pass" and res2["verdict"] == "pass" and not only1 and not only2 and not diff)
        parity = {"matched": matched, "only_in_primary": only1, "only_in_compare": only2, "sha256_mismatch": diff}
        lines.append(
            f"双副本 SHA-256 对账：{'PASS（完全一致）' if matched else 'FAIL（存在差异）'} "
            f"[仅主目录={len(only1)}, 仅副本={len(only2)}, 哈希不一致={len(diff)}]"
        )

    return {
        "verdict": res["verdict"],
        "source_type": res.get("source_type"),
        "blk_count": res.get("blk_count", 0),
        "dds_count": res.get("dds_count", 0),
        "tga_count": res.get("tga_count", 0),
        "errors": res["errors"],
        "warnings": res["warnings"],
        "dual_copy_parity": parity,
        "summary": "\n".join(lines),
    }


_CYCLES_EXTERNAL_RENDER_SCRIPT = r'''
import json, math, os, sys
import bpy
from mathutils import Vector

argv = sys.argv
cfg = json.loads(open(argv[argv.index("--") + 1], "r", encoding="utf-8").read())

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=cfg["scene"])

vis = cfg.get("visibility") or {}
meshes = []
for obj in list(bpy.context.scene.objects):
    if vis.get(obj.name) is False:
        obj.hide_render = True
        obj.hide_viewport = True
    elif obj.type == "MESH" and not obj.hide_render:
        meshes.append(obj)

if not meshes:
    raise RuntimeError("No visible meshes in scene.glb")

# Compute scene bounding box
min_v = [1e9, 1e9, 1e9]
max_v = [-1e9, -1e9, -1e9]
for obj in meshes:
    for corner in obj.bound_box:
        wc = obj.matrix_world @ Vector(corner)
        for i in range(3):
            if wc[i] < min_v[i]: min_v[i] = float(wc[i])
            if wc[i] > max_v[i]: max_v[i] = float(wc[i])

center = Vector([(min_v[i] + max_v[i]) * 0.5 for i in range(3)])
span = Vector([max(max_v[i] - min_v[i], 1e-3) for i in range(3)])
radius = span.length * 0.5

# Configure Cycles (GPU if available)
sc = bpy.context.scene
sc.render.engine = "CYCLES"
sc.cycles.samples = 32
sc.cycles.use_adaptive_sampling = True
sc.cycles.use_denoising = True
sc.cycles.max_bounces = 6
sc.render.resolution_x = int(cfg["width"])
sc.render.resolution_y = int(cfg["height"])
sc.render.resolution_percentage = 100
sc.render.image_settings.file_format = "PNG"
sc.render.image_settings.color_mode = "RGB"
sc.render.image_settings.color_depth = "8"
sc.view_settings.view_transform = "AgX"

try:
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for btype in ("OPTIX", "CUDA", "HIP", "METAL"):
        try:
            prefs.compute_device_type = btype
            prefs.get_devices()
            if any(d.type == btype for d in prefs.devices):
                for d in prefs.devices:
                    d.use = (d.type == btype)
                sc.cycles.device = "GPU"
                break
        except Exception:
            pass
except Exception:
    pass

# Studio neutral world + 3-point lighting
world = bpy.data.worlds.new("WTCS_Studio")
world.use_nodes = True
bg = world.node_tree.nodes["Background"]
bg.inputs["Color"].default_value = (0.045, 0.055, 0.070, 1.0)
bg.inputs["Strength"].default_value = 0.85
sc.world = world

def _add_area(name, loc, energy, size, color):
    ld = bpy.data.lights.new(name, type="AREA")
    ld.energy = energy * (radius ** 2)
    ld.size = size * radius
    ld.color = color
    lo = bpy.data.objects.new(name, ld)
    sc.collection.objects.link(lo)
    lo.location = center + Vector(loc) * radius
    direction = center - lo.location
    lo.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

_add_area("Key",  ( 2.2, -2.0,  2.4), 26.0, 2.2, (1.00, 0.98, 0.95))
_add_area("Fill", (-2.6, -1.6,  1.4), 10.5, 3.0, (0.88, 0.94, 1.00))
_add_area("Rim",  (-1.8,  2.8,  2.0), 14.0, 2.0, (0.92, 1.00, 0.90))

# Setup camera from Arachne camera payload (glTF Y-up -> Blender Z-up mapping if provided)
cam_data = bpy.data.cameras.new("WTCS_Cam")
cam_obj = bpy.data.objects.new("WTCS_Cam", cam_data)
sc.collection.objects.link(cam_obj)
sc.camera = cam_obj

cam_in = cfg.get("camera") or {}
if cam_in.get("eye") and cam_in.get("target"):
    # glTF importer rotates Y-up into Blender Z-up: (x, y, z)_gltf -> (x, -z, y)_blender
    def _g2b(v):
        return Vector((float(v[0]), -float(v[2]), float(v[1])))
    eye = _g2b(cam_in["eye"])
    tgt = _g2b(cam_in["target"])
    cam_obj.location = eye
    cam_obj.rotation_euler = (tgt - eye).to_track_quat("-Z", "Y").to_euler()
    if cam_in.get("projection") == "orthographic" and cam_in.get("orthoHeight"):
        cam_data.type = "ORTHO"
        aspect = float(cfg["width"]) / max(1.0, float(cfg["height"]))
        cam_data.ortho_scale = float(cam_in["orthoHeight"]) * max(1.0, aspect)
    else:
        cam_data.type = "PERSP"
        fov_deg = float(cam_in.get("fov") or 40.0)
        cam_data.sensor_fit = "VERTICAL"
        cam_data.angle_y = math.radians(max(10.0, min(110.0, fov_deg)))
else:
    eye = center + Vector((1.8, -2.2, 1.05)).normalized() * (radius * 2.85)
    cam_obj.location = eye
    cam_obj.rotation_euler = (center - eye).to_track_quat("-Z", "Y").to_euler()
    cam_data.lens = 50.0

cam_data.clip_start = max(0.01, radius * 0.01)
cam_data.clip_end = max(500.0, radius * 40.0)
sc.render.filepath = cfg["output"]
bpy.ops.render.render(write_still=True)
'''


def _cmd_cycles_render(params):
    _ensure_scripts_on_path()
    import wt_env

    env = wt_env.resolve_env()
    bexe = env.get("blender_exe")
    if not bexe or not os.path.isfile(bexe):
        raise RuntimeError("未找到本机 Blender 4.x 可执行文件，请在 config.json 或环境变量 WT_BLENDER_EXE 中配置。")

    scene_glb = params.get("scene")
    out_png = params.get("output")
    if not scene_glb or not os.path.isfile(scene_glb):
        raise RuntimeError(f"场景文件不存在：{scene_glb}")
    if not out_png:
        raise RuntimeError("未提供渲染输出路径。")

    with tempfile.TemporaryDirectory(prefix="wtcs_aep_render_") as td:
        worker_py = os.path.join(td, "render_worker.py")
        cfg_json = os.path.join(td, "cfg.json")
        Path(worker_py).write_text(_CYCLES_EXTERNAL_RENDER_SCRIPT, encoding="utf-8")
        Path(cfg_json).write_text(json.dumps({
            "scene": scene_glb,
            "output": out_png,
            "width": int(params.get("width") or 1280),
            "height": int(params.get("height") or 720),
            "camera": params.get("camera"),
            "visibility": params.get("visibility") or {},
        }), encoding="utf-8")
        proc = subprocess.run(
            [bexe, "--background", "--factory-startup", "--python", worker_py, "--", cfg_json],
            capture_output=True,
            text=True,
            timeout=110,
        )
        if proc.returncode != 0 or not os.path.isfile(out_png):
            tail = (proc.stderr or proc.stdout or "")[-600:]
            raise RuntimeError(f"Blender Cycles 渲染失败 (rc={proc.returncode}): {tail}")
    return {"rendered": True}


def _cmd_blindspot_audit(params):
    scripts_dir = _ensure_scripts_on_path()
    import wt_env

    prof_path = str(params.get("profile-path") or "").strip()
    if not prof_path or not os.path.isfile(prof_path):
        raise ValueError(f"未找到 vehicle_profile.json：{prof_path}")
    views = str(params.get("views") or "").strip()
    res = int(params.get("res") or 1024)
    out_dir = str(params.get("out-dir") or "").strip()

    env = wt_env.resolve_env()
    py_exe = env.get("blender_python") or sys.executable
    bexe = env.get("blender_exe")
    if not bexe or not os.path.isfile(bexe):
        raise RuntimeError("未找到本机 Blender 可执行文件，请在 config.json 中配置 blender_exe。")

    prof = json.loads(Path(prof_path).read_text(encoding="utf-8-sig"))
    if not out_dir:
        out_dir = str(Path(prof["bake_dir"]) / "_blindspot")
    Path(out_dir).mkdir(parents=True, exist_ok=True)

    script = os.path.join(scripts_dir, "wt_blindspot_audit.py")
    cmd = [py_exe, script, "--profile", prof_path, "--res", str(res), "--out-dir", out_dir, "--blender-exe", bexe]
    if views:
        cmd.extend(["--views", views])
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=150)
    rep_path = os.path.join(out_dir, "blindspot_report.json")
    if proc.returncode != 0 or not os.path.isfile(rep_path):
        raise RuntimeError(f"四级盲区审计失败 (rc={proc.returncode}): {(proc.stderr or proc.stdout or '')[-500:]}")

    rep = json.loads(Path(rep_path).read_text(encoding="utf-8"))
    ms = rep.get("mesh_sanitization") or {}
    lines = [
        f"载具：{rep.get('unit_id')} ({rep.get('vehicle_type')}) | 设计视图：{','.join(rep.get('design_views') or [])}",
        f"几何体检：剥离 FX 面={ms.get('stripped_fx_faces', 0)}，闭合壳体={ms.get('closed_shells', 0)}，修复倒置法线={ms.get('inverted_closed_shells_fixed', 0)}，开放壳体={ms.get('open_shells', 0)}",
    ]
    for role, rr in (rep.get("roles") or {}).items():
        tt = rr.get("tiers_of_total_pct") or {}
        tu = rr.get("tiers_of_uncovered_pct") or {}
        lines.append(
            f"[{role}] 已覆盖={rr.get('covered_pct')}% | 未覆盖={rr.get('uncovered_pct')}% | "
            f"高显著性关键缺口={tt.get('tier3_high_saliency_gap')}% 全机 ({tu.get('tier3_high_saliency_gap')}% 未覆盖)"
        )
        lines.append(
            f"  盲区拆解：对称可解={tu.get('tier1_symmetry_solvable')}% | 特殊角度={tu.get('tier2_rare_angle')}% | 真不可见={tu.get('tier0_occluded')}%"
        )
        if rr.get("blindspot_4tier_png"):
            lines.append(f"  四级盲区图：{rr['blindspot_4tier_png']}")
        if rr.get("saliency_heatmap_png"):
            lines.append(f"  显著性热图：{rr['saliency_heatmap_png']}")

    return {"report_path": rep_path, "report": rep, "summary": "\n".join(lines)}


def _cmd_seam_audit(params):
    scripts_dir = _ensure_scripts_on_path()
    import wt_env

    target = str(params.get("qc-or-final") or "").strip()
    spec_path = str(params.get("spec-path") or "").strip()
    rerun = bool(params.get("rerun", False))

    qc_path = None
    if target:
        p = Path(target)
        if p.is_file():
            qc_path = p
        elif p.is_dir():
            cand = p / "qc_report.json"
            if cand.is_file():
                qc_path = cand

    if rerun or qc_path is None:
        if not spec_path or not os.path.isfile(spec_path):
            raise ValueError("未找到现有 qc_report.json，请提供有效的 qc-or-final 或同时提供 spec-path 以重跑质检。")
        env = wt_env.resolve_env()
        py_exe = env.get("blender_python") or sys.executable
        spec = json.loads(Path(spec_path).read_text(encoding="utf-8-sig"))
        final_dir = Path(target) if (target and Path(target).is_dir()) else (Path(env["work_dir"]) / "final_png" / (spec.get("skin_name") or "custom"))
        qc_path = final_dir / "qc_report.json"
        cmd = [
            py_exe, os.path.join(scripts_dir, "compose_wt_skin.py"),
            "--spec", spec_path, "--final-dir", str(final_dir), "--brief",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=150)
        if proc.returncode != 0 or not qc_path.is_file():
            raise RuntimeError(f"伪接缝质检运行失败 (rc={proc.returncode}): {(proc.stderr or proc.stdout or '')[-500:]}")

    rep = json.loads(qc_path.read_text(encoding="utf-8"))
    seams = ((rep.get("surface_checks") or {}).get("uv_seam_audit") or {})
    lines = [
        f"涂装：{rep.get('skin_name')} ({rep.get('unit_id')}) | QC 综合状态：{str(rep.get('verdict', '')).upper()}",
    ]
    if not seams:
        lines.append("未在 qc_report.json 中检测到 uv_seam_audit 数据。")
    for role, sv in seams.items():
        lines.append(
            f"[{role}] 状态={str(sv.get('status', '')).upper()} | 采样={sv.get('seam_edges_sampled')}/{sv.get('seam_edges_total')} 条"
        )
        lines.append(
            f"  总接缝 P90 ΔE={sv.get('p90_delta_e')} (高色差 {sv.get('high_contrast_seam_pct')}%) | "
            f"声明式豁免设计边界={sv.get('intentional_boundary_seams', 0)} 条"
        )
        lines.append(
            f"  真实伪接缝：检查={sv.get('artifact_seams_checked', 0)} 条 | "
            f"伪接缝 P90 ΔE={sv.get('artifact_p90_delta_e')} | 超标点={sv.get('artifact_high_contrast_count', 0)} 处 ({sv.get('artifact_high_contrast_pct')}%)"
        )
        if sv.get("artifact_diag_png"):
            lines.append(f"  红/青双色诊断图：{sv['artifact_diag_png']}")

    return {"qc_report_path": str(qc_path), "uv_seam_audit": seams, "summary": "\n".join(lines)}


def _cmd_ordnance_pack(params):
    scripts_dir = _ensure_scripts_on_path()
    import wt_env
    import wt_skin_toolkit as tk

    unit_id = str(params.get("unit-id") or "").strip()
    mode = str(params.get("mode") or "discover").strip().lower()
    flt = str(params.get("filter") or "").strip()
    spec_path = str(params.get("spec-path") or "").strip()
    skin_dir = str(params.get("skin-dir") or "").strip()

    if not unit_id and mode in ("discover", "init-spec"):
        raise ValueError("请输入战机精确 unit-id（如 j_16、su_25tm）。")

    env = wt_env.resolve_env()
    if mode == "discover":
        # Fast template-based slot discovery (<0.2s, zero Blender startup)
        tpl_dir = None
        if env.get("userskins_dir"):
            cand = Path(env["userskins_dir"]) / f"template_{unit_id}"
            if cand.is_dir():
                tpl_dir = cand
        slots = []
        if tpl_dir:
            tpl_blk = tpl_dir / f"{unit_id}.blk"
            if tpl_blk.is_file():
                import re as _re_ord
                blk_txt = tpl_blk.read_text(encoding="utf-8", errors="replace")
                raw_froms = sorted(set(_re_ord.findall(r'from:t="([^"]+)"', blk_txt)))
                kws = [k.strip().lower() for k in flt.split(",") if k.strip()]
                for fr in raw_froms:
                    low = fr.lower()
                    if any(tag in low for tag in ("missile", "bomb", "pod", "tank", "rocket", "pl_", "aim_", "r_", "kh_", "mica", "magic", "lgb", "ld_10", "yj_")):
                        if (not kws) or any(k in low for k in kws):
                            slots.append(fr)
        lines = [
            f"战机：{unit_id} | 模板目录：{str(tpl_dir) if tpl_dir else '未找到 template_' + unit_id}",
            f"检出挂弹/吊舱槽位：{len(slots)} 项" + (f"（过滤：{flt}）" if flt else ""),
        ]
        for s in slots[:30]:
            lines.append(f"  - {s}")
        if not slots:
            lines.append("提示：请先在游戏机库为该机生成涂装模板，或改用 mode=init-spec 直接从客户端 aces.vromfs.bin 发现。")
        return {"unit_id": unit_id, "mode": mode, "slots": slots, "summary": "\n".join(lines)}

    py_exe = env.get("blender_python") or sys.executable
    ord_script = os.path.join(scripts_dir, "paint_wt_ordnance.py")
    if mode == "init-spec":
        if not spec_path:
            spec_path = str(Path(env["work_dir"]) / f"{unit_id}_ordnance_spec.json")
        cmd = [py_exe, ord_script, "--init-spec", "--unit", unit_id, "--out", spec_path]
        if flt:
            cmd.extend(["--filter", flt])
    elif mode == "preview":
        if not spec_path or not os.path.isfile(spec_path):
            raise ValueError(f"preview 模式需要有效 spec-path：{spec_path}")
        cmd = [py_exe, ord_script, "--spec", spec_path, "--render-preview"]
    elif mode == "deploy":
        if not spec_path or not os.path.isfile(spec_path):
            raise ValueError(f"deploy 模式需要有效 spec-path：{spec_path}")
        if not skin_dir or not os.path.isdir(skin_dir):
            raise ValueError(f"deploy 模式需要有效目标 UserSkins 目录：{skin_dir}")
        cmd = [py_exe, ord_script, "--spec", spec_path, "--deploy", "--skin-dir", skin_dir]
    else:
        raise ValueError(f"不支持的 mode：{mode}")

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    out_tail = (proc.stdout or "").strip().splitlines()[-15:]
    if proc.returncode != 0:
        raise RuntimeError(f"3D 挂弹引擎执行失败 (rc={proc.returncode}): {(proc.stderr or proc.stdout or '')[-500:]}")
    return {
        "unit_id": unit_id,
        "mode": mode,
        "spec_path": spec_path,
        "summary": "\n".join(out_tail) if out_tail else f"ordnance-pack ({mode}) 执行完成。",
    }


def _dispatch(method, params):
    cmd = str(method or "").split(".")[-1]
    if cmd == "lookup-unit":
        return _cmd_lookup_unit(params)
    if cmd == "pbr-preset":
        return _cmd_pbr_preset(params)
    if cmd == "analyze-ref":
        return _cmd_analyze_ref(params)
    if cmd == "verify-skin":
        return _cmd_verify_skin(params)
    if cmd == "blindspot-audit":
        return _cmd_blindspot_audit(params)
    if cmd == "seam-audit":
        return _cmd_seam_audit(params)
    if cmd == "ordnance-pack":
        return _cmd_ordnance_pack(params)
    if cmd == "cycles-render":
        return _cmd_cycles_render(params)
    raise ValueError(f"不支持的命令：{method}")


def main():
    request = json.load(sys.stdin)
    reply = {"jsonrpc": "2.0", "id": request.get("id")}
    # Isolate stdout strictly for the JSON-RPC response; route noisy library prints to stderr
    stdout_fd = os.dup(1)
    os.dup2(2, 1)
    try:
        reply["result"] = _dispatch(request.get("method"), request.get("params") or {})
    except Exception as exc:
        reply["error"] = {"code": -32000, "message": str(exc)[:380] or type(exc).__name__}
    with os.fdopen(stdout_fd, "w", encoding="utf-8") as out:
        json.dump(reply, out, ensure_ascii=False)


if __name__ == "__main__":
    main()
