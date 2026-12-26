"""
Offline Single-File 3D/2D Interactive Livery Positioning Studio (export_studio_preview.py).

Generates a zero-CDN, 100% offline-capable `studio_preview.html` workbench for any War Thunder
ground or air vehicle prepared by `prep_wt_vehicle.py`:
  - Pure-Python glTF lightweight 3D mesh extractor (~0.2s, zero Blender startup) aligned exactly
    to Blender/War Thunder right-handed Z-up coordinates (`vehicle_profile.json` bbox & safe_zones)
  - Interactive 3D Canvas Viewport (drag orbit, wheel zoom, quick camera views, shaded hull/turret/gun
    mesh, live 3D safe_rect / safe_circle overlays, and real-time 3D decal projection frames)
  - Interactive 2D Metric Tangent-Plane Canvas (meters ruler grid, real decal image thumbnails,
    mouse drag/scale/rotate, circle-clip preview, and out-of-safe-zone live warnings)
  - One-click `导出 skin_spec.json` download + `复制增量烘焙命令` button for instant turnaround

Usage:
  python export_studio_preview.py --spec skin_spec.json [--out studio_preview.html]
  python export_studio_preview.py --profile vehicle_profile.json --out studio_preview.html
"""

import argparse
import base64
import io
import json
import math
import os
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def _encode_thumb_data_uri(img_path, max_dim=384, preserve_alpha=True):
    if not img_path or not os.path.isfile(img_path):
        return None
    try:
        im = Image.open(img_path)
        has_alpha = preserve_alpha and ("A" in im.getbands())
        im = im.convert("RGBA" if has_alpha else "RGB")
        w, h = im.size
        sc = min(1.0, float(max_dim) / max(1, max(w, h)))
        if sc < 1.0:
            im = im.resize((max(8, int(round(w * sc))), max(8, int(round(h * sc)))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        if has_alpha:
            im.save(buf, format="PNG", optimize=True)
            mime = "image/png"
        else:
            im.save(buf, format="JPEG", quality=84, optimize=True)
            mime = "image/jpeg"
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception:
        return None


def _mat4_from_node(node):
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T
    M = np.eye(4, dtype=np.float64)
    if "scale" in node:
        sx, sy, sz = node["scale"]
        M = M @ np.diag([sx, sy, sz, 1.0])
    if "rotation" in node:
        qx, qy, qz, qw = node["rotation"]
        R = np.array([
            [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw), 0],
            [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw), 0],
            [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy), 0],
            [0, 0, 0, 1],
        ], dtype=np.float64)
        M = R @ M
    if "translation" in node:
        tx, ty, tz = node["translation"]
        T = np.eye(4, dtype=np.float64)
        T[:3, 3] = [tx, ty, tz]
        M = T @ M
    return M


def _extract_gltf_mesh_for_canvas(gltf_path, prof, max_tris=2200):
    """
    Pure-Python lightweight 3D mesh extractor from wt-unpack glTF + .bin.
    Converts glTF Y-up -> Blender/profile Z-up ((x, y, z) -> (x, -z, y)),
    prioritizes largest visual armor/airframe triangles, and outputs compact
    quantized vertex + triangle arrays ready for smooth 60FPS HTML5 Canvas 3D.
    """
    gpath = Path(gltf_path)
    if not gpath.is_file():
        return {"verts": [], "tris": [], "tri_parts": []}

    g = json.loads(gpath.read_text(encoding="utf-8-sig"))
    buffers_raw = []
    for buf in g.get("buffers") or []:
        uri = buf.get("uri") or ""
        if uri.startswith("data:"):
            buffers_raw.append(base64.b64decode(uri.split(",", 1)[1]))
        else:
            bp = gpath.parent / uri
            buffers_raw.append(bp.read_bytes() if bp.is_file() else b"")

    bviews = g.get("bufferViews") or []
    accs = g.get("accessors") or []

    comp_dtype = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
    type_n = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}

    def _read_accessor(idx):
        acc = accs[idx]
        bv = bviews[acc["bufferView"]]
        raw = buffers_raw[bv.get("buffer", 0)]
        off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        dt = comp_dtype[acc["componentType"]]
        ncomp = type_n[acc["type"]]
        cnt = acc["count"]
        stride = bv.get("byteStride")
        item_sz = np.dtype(dt).itemsize * ncomp
        if not stride or stride == item_sz:
            arr = np.frombuffer(raw, dtype=dt, count=cnt * ncomp, offset=off)
            return arr.reshape((cnt, ncomp)) if ncomp > 1 else arr
        out = np.empty((cnt, ncomp), dtype=dt)
        for i in range(cnt):
            p = off + i * stride
            out[i] = np.frombuffer(raw, dtype=dt, count=ncomp, offset=p)
        return out if ncomp > 1 else out[:, 0]

    # Build node world transforms (standard glTF tree)
    nodes = g.get("nodes") or []
    parent_map = {}
    for ni, nd in enumerate(nodes):
        for ch in nd.get("children") or []:
            parent_map[ch] = ni
    world_mats = {}

    def _get_world(ni):
        if ni in world_mats:
            return world_mats[ni]
        M = _mat4_from_node(nodes[ni])
        if ni in parent_map:
            M = _get_world(parent_map[ni]) @ M
        world_mats[ni] = M
        return M

    # Map material slot index -> part code (0=body, 1=turret, 2=gun, 3=other, -1=skip)
    pg = prof.get("primary_groups") or {}
    body_s = set(pg.get("body", {}).get("slots") or [])
    turret_s = set(pg.get("turret", {}).get("slots") or [])
    gun_s = set(pg.get("gun", {}).get("slots") or [])
    skip_kw = ("glass", "canopy", "flame", "afterburner", "optic", "cockpit", "net_")
    mats_gltf = g.get("materials") or []

    def _part_for_mat(mi):
        if mi in body_s:
            return 0
        if mi in turret_s:
            return 1
        if mi in gun_s:
            return 2
        if mi is not None and 0 <= mi < len(mats_gltf):
            mname = (mats_gltf[mi].get("name") or "").lower()
            if any(k in mname for k in skip_kw):
                return -1
        return 3

    # Axis conversion glTF Y-up -> Blender Z-up
    R_yup_to_zup = np.array([
        [1.0,  0.0, 0.0],
        [0.0,  0.0, -1.0],
        [0.0,  1.0, 0.0],
    ], dtype=np.float64)

    all_tris_v0 = []
    all_tris_v1 = []
    all_tris_v2 = []
    all_parts = []
    all_areas = []

    meshes = g.get("meshes") or []
    mesh_nodes = [(ni, nd["mesh"]) for ni, nd in enumerate(nodes) if "mesh" in nd]
    if not mesh_nodes and meshes:
        mesh_nodes = [(-1, 0)]

    for ni, mesh_idx in mesh_nodes:
        W = _get_world(ni) if ni >= 0 else np.eye(4, dtype=np.float64)
        mesh = meshes[mesh_idx]
        for prim in mesh.get("primitives") or []:
            if prim.get("mode", 4) != 4:
                continue
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            mi = prim.get("material", 0)
            pcode = _part_for_mat(mi)
            if pcode < 0:
                continue

            pos = _read_accessor(attrs["POSITION"]).astype(np.float64)
            if len(pos) < 3:
                continue
            if not np.allclose(W, np.eye(4)):
                pos = (pos @ W[:3, :3].T) + W[:3, 3]
            pos_b = (pos @ R_yup_to_zup.T).astype(np.float32)

            if "indices" in prim:
                idxs = _read_accessor(prim["indices"]).astype(np.int64).ravel()
                nt = len(idxs) // 3
                if nt == 0:
                    continue
                tri_i = idxs[:nt * 3].reshape(nt, 3)
            else:
                nt = len(pos_b) // 3
                if nt == 0:
                    continue
                tri_i = np.arange(nt * 3, dtype=np.int64).reshape(nt, 3)

            v0 = pos_b[tri_i[:, 0]]
            v1 = pos_b[tri_i[:, 1]]
            v2 = pos_b[tri_i[:, 2]]
            cross = np.cross(v1 - v0, v2 - v0)
            areas = 0.5 * np.linalg.norm(cross, axis=1)
            # Filter degenerate / microscopic rivet triangles
            keep = areas > 1e-4
            if not keep.any():
                continue
            # Slight weight boost for primary hull/turret/gun silhouette triangles
            w_boost = 1.4 if pcode in (0, 1, 2) else 0.7
            all_tris_v0.append(v0[keep])
            all_tris_v1.append(v1[keep])
            all_tris_v2.append(v2[keep])
            all_parts.append(np.full(int(keep.sum()), pcode, dtype=np.int32))
            all_areas.append(areas[keep] * w_boost)

    if not all_tris_v0:
        return {"verts": [], "tris": [], "tri_parts": []}

    v0 = np.concatenate(all_tris_v0, axis=0)
    v1 = np.concatenate(all_tris_v1, axis=0)
    v2 = np.concatenate(all_tris_v2, axis=0)
    parts = np.concatenate(all_parts, axis=0)
    scores = np.concatenate(all_areas, axis=0)

    n_total = len(scores)
    if n_total > max_tris:
        # Take top 75% largest faces + 25% stratified sample across remaining medium faces so silhouettes stay complete
        n_top = int(max_tris * 0.75)
        order = np.argsort(scores)[::-1]
        pick_top = order[:n_top]
        rem = order[n_top:]
        n_rem = max_tris - n_top
        if len(rem) > n_rem:
            step = max(1, len(rem) // n_rem)
            pick_rem = rem[::step][:n_rem]
        else:
            pick_rem = rem
        pick = np.concatenate([pick_top, pick_rem])
        v0, v1, v2, parts = v0[pick], v1[pick], v2[pick], parts[pick]

    # Deduplicate vertices quantized to 2mm for compact JSON
    raw_v = np.concatenate([v0, v1, v2], axis=0)
    q_v = np.round(raw_v * 500.0).astype(np.int32)
    uniq_q, inv = np.unique(q_v, axis=0, return_inverse=True)
    verts_f = np.round(uniq_q.astype(np.float32) / 500.0, 3)
    nt_out = len(v0)
    t_idx = np.stack([inv[:nt_out], inv[nt_out:2 * nt_out], inv[2 * nt_out:]], axis=1)

    return {
        "verts": verts_f.ravel().tolist(),
        "tris": t_idx.ravel().tolist(),
        "tri_parts": parts.tolist(),
        "source_tris": int(n_total),
        "rendered_tris": int(nt_out),
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>WT Custom Skin Studio — __UNIT_ID__</title>
<style>
:root{--bg:#0d1118;--panel:#151b26;--panel2:#1c2433;--border:#2a3548;--text:#e6edf7;--muted:#8fa0b8;--accent:#4ab8f0;--ok:#38d399;--warn:#f6b73c;--err:#f45b69;}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif;font-size:13px;height:100vh;display:flex;flex-direction:column;overflow:hidden}
header{display:flex;align-items:center;justify-content:space-between;padding:8px 14px;background:var(--panel);border-bottom:1px solid var(--border);gap:10px;flex-shrink:0}
.brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:14px}
.badge{padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;background:#1e3a5f;color:#8ed4ff;border:1px solid #2b5485}
.badge.ok{background:#12382c;color:#6ef0be;border-color:#1e664f}
.badge.warn{background:#423112;color:#ffd06b;border-color:#785719}
.toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
button,select,input{background:var(--panel2);color:var(--text);border:1px solid var(--border);border-radius:5px;padding:5px 9px;font-size:12px;font-family:inherit}
button{cursor:pointer;transition:background .15s,border-color .15s}
button:hover{background:#253147;border-color:#445a7c}
button.primary{background:#1b6ca8;border-color:#2c8bd1;color:#fff;font-weight:600}
button.primary:hover{background:#2382c9}
button.danger{background:#4c1d24;border-color:#802c38;color:#ffb4bc}
button.active{background:#1d4e78;border-color:var(--accent);color:#fff}
.main{flex:1;display:grid;grid-template-columns:1.05fr 1.15fr 330px;min-height:0}
.pane{display:flex;flex-direction:column;border-right:1px solid var(--border);min-height:0;position:relative}
.pane:last-child{border-right:none}
.pane-hdr{display:flex;align-items:center;justify-content:space-between;padding:7px 10px;background:var(--panel);border-bottom:1px solid var(--border);gap:6px;flex-wrap:wrap}
.pane-title{font-weight:600;font-size:12px;color:#b8c7dc;text-transform:uppercase;letter-spacing:.4px}
.canvas-wrap{flex:1;position:relative;background:#0a0e14;overflow:hidden}
canvas{display:block;width:100%;height:100%}
.overlay-bar{position:absolute;bottom:8px;left:8px;right:8px;display:flex;justify-content:space-between;align-items:center;pointer-events:none;font-size:11px;color:#9eb0c8}
.overlay-pill{background:rgba(13,17,24,.82);border:1px solid var(--border);padding:3px 8px;border-radius:4px;pointer-events:auto}
.zone-pills{display:flex;gap:4px;flex-wrap:wrap;padding:6px 8px;background:#111722;border-bottom:1px solid var(--border)}
.zone-pill{padding:3px 7px;font-size:11px;border-radius:4px}
.inspector{display:flex;flex-direction:column;background:var(--panel);overflow-y:auto;padding:10px;gap:10px}
.card{background:var(--panel2);border:1px solid var(--border);border-radius:7px;padding:9px;display:flex;flex-direction:column;gap:7px}
.card h3{font-size:12px;color:#9cc9f0;display:flex;justify-content:space-between;align-items:center}
.decal-list{display:flex;flex-direction:column;gap:4px;max-height:175px;overflow-y:auto}
.decal-item{display:flex;align-items:center;justify-content:space-between;padding:5px 7px;border-radius:5px;background:#131a26;border:1px solid transparent;cursor:pointer;gap:6px}
.decal-item:hover{border-color:#3a4b68}
.decal-item.sel{background:#182b44;border-color:var(--accent)}
.decal-meta{font-size:11px;color:var(--muted)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.grid4{display:grid;grid-template-columns:repeat(4,1fr);gap:4px}
.field{display:flex;flex-direction:column;gap:3px}
.field label{font-size:11px;color:var(--muted)}
.field input[type=number],.field input[type=text],.field select{width:100%;padding:4px 6px}
.row{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.chk{display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer}
.toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#1c3d5e;border:1px solid var(--accent);color:#fff;padding:7px 14px;border-radius:6px;font-size:12px;opacity:0;pointer-events:none;transition:opacity .2s;z-index:99}
.toast.show{opacity:1}
.gallery-modal{position:fixed;inset:0;background:rgba(7,10,16,.88);display:none;align-items:center;justify-content:center;z-index:50;padding:24px}
.gallery-modal.open{display:flex}
.gallery-box{background:var(--panel);border:1px solid var(--border);border-radius:8px;max-width:1180px;max-height:90vh;width:100%;display:flex;flex-direction:column;overflow:hidden}
.gallery-body{padding:14px;overflow-y:auto;display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:12px}
.gallery-body img{width:100%;border-radius:5px;border:1px solid var(--border)}
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>WT Custom Skin Studio</span>
    <span class="badge" id="hdrUnit">__UNIT_ID__</span>
    <span class="badge ok" id="hdrType">GROUND</span>
    <span style="font-size:11px;color:var(--muted)" id="hdrTris"></span>
  </div>
  <div class="toolbar">
    <label style="font-size:11px;color:var(--muted)">风格:</label>
    <select id="selStyle"></select>
    <label style="font-size:11px;color:var(--muted)">PBR:</label>
    <select id="selPbr"></select>
    <button id="btnGallery" style="display:none">参考图 / 冲突诊断</button>
    <button id="btnCopyCmd">复制增量烘焙命令</button>
    <button class="primary" id="btnExport">导出 skin_spec.json</button>
  </div>
</header>

<div class="main">
  <!-- LEFT: 3D INTERACTIVE VIEWPORT -->
  <section class="pane">
    <div class="pane-hdr">
      <span class="pane-title">3D 实车几何与投影框预览</span>
      <div class="row">
        <button data-cam="fl">左前</button>
        <button data-cam="rr">右后</button>
        <button data-cam="top">正顶</button>
        <button data-cam="left">左侧</button>
        <button data-cam="right">右侧</button>
        <button data-cam="front">正前</button>
      </div>
    </div>
    <div class="canvas-wrap">
      <canvas id="cv3d"></canvas>
      <div class="overlay-bar">
        <span class="overlay-pill">左键拖动旋转 · 滚轮缩放 · 右键/Shift拖动平移</span>
        <span class="overlay-pill" id="camInfo">az=38° el=24°</span>
      </div>
    </div>
  </section>

  <!-- CENTER: 2D METRIC TANGENT-PLANE DECAL EDITOR -->
  <section class="pane">
    <div class="pane-hdr">
      <span class="pane-title">2D 切平面米制标尺工坊（拖拽移动 / 角柄缩放）</span>
      <div class="row">
        <span class="badge" id="zoneSafeBadge">safe_rect</span>
        <button id="btnSnapRect">对齐 safe_rect</button>
        <button id="btnSnapCircle">居中 safe_circle</button>
      </div>
    </div>
    <div class="zone-pills" id="zonePills"></div>
    <div class="canvas-wrap">
      <canvas id="cv2d"></canvas>
      <div class="overlay-bar">
        <span class="overlay-pill" id="cursor2d">u=0.00m, v=0.00m</span>
        <span class="overlay-pill" id="warn2d" style="color:var(--ok)">区域正常</span>
      </div>
    </div>
  </section>

  <!-- RIGHT: INSPECTOR -->
  <aside class="inspector">
    <div class="card">
      <h3>
        <span>贴花图层 (<span id="decalCount">0</span>)</span>
        <span class="row">
          <button id="btnAddDecal">+ 新增</button>
          <button id="btnDupDecal">复制</button>
          <button class="danger" id="btnDelDecal">删除</button>
        </span>
      </h3>
      <div class="decal-list" id="decalList"></div>
    </div>

    <div class="card" id="decalEditor" style="display:none">
      <h3><span>选中贴花属性</span><span id="edZoneTag" class="badge"></span></h3>
      <div class="grid2">
        <div class="field"><label>ID</label><input type="text" id="edId"></div>
        <div class="field"><label>区域 (zone)</label><select id="edZone"></select></div>
        <div class="field"><label>形状 (shape)</label>
          <select id="edShape">
            <option value="soft_rect">soft_rect</option>
            <option value="full_rect">full_rect</option>
            <option value="portrait">portrait</option>
            <option value="circle">circle</option>
            <option value="ring">ring</option>
          </select>
        </div>
        <div class="field"><label>定位模式</label>
          <select id="edPlacement">
            <option value="bounds">bounds (米制精确定位)</option>
            <option value="safe_rect">safe_rect (安全矩形)</option>
            <option value="safe_circle">safe_circle (最大内切圆)</option>
          </select>
        </div>
      </div>

      <div class="field">
        <label>米制边界 bounds [u0, u1, v0, v1] (m)</label>
        <div class="grid4">
          <input type="number" step="0.02" id="edU0" title="u0">
          <input type="number" step="0.02" id="edU1" title="u1">
          <input type="number" step="0.02" id="edV0" title="v0">
          <input type="number" step="0.02" id="edV1" title="v1">
        </div>
      </div>

      <div class="grid2">
        <div class="field"><label>缩放 scale</label><input type="number" step="0.02" min="0.05" max="2.5" id="edScale"></div>
        <div class="field"><label>旋转 deg</label><input type="number" step="1" min="-180" max="180" id="edRot"></div>
        <div class="field"><label>羽化 feather</label><input type="number" step="0.01" min="0" max="0.5" id="edFeather"></div>
        <div class="field"><label>层级 z_order</label><input type="number" step="1" id="edZ"></div>
      </div>

      <div class="field">
        <label>图片路径 image（本地上传仅用于画布预览）</label>
        <input type="text" id="edImage" placeholder="绝对路径或相对路径">
        <input type="file" id="edFilePick" accept="image/*" style="margin-top:3px;font-size:11px">
      </div>

      <div class="row">
        <label class="chk"><input type="checkbox" id="edFlipX">水平翻转</label>
        <label class="chk"><input type="checkbox" id="edFlipY">垂直翻转</label>
        <label class="chk"><input type="checkbox" id="edAllowMirror">允许左右镜像</label>
        <label class="chk"><input type="checkbox" id="edAllowConf">允许UV冲突区</label>
      </div>
    </div>

    <div class="card">
      <h3><span>实时 skin_spec.json 摘要</span></h3>
      <pre id="specPreview" style="font-size:10px;color:#9eb3cc;max-height:140px;overflow:auto;background:#0d121a;padding:6px;border-radius:4px"></pre>
    </div>
  </aside>
</div>

<div class="gallery-modal" id="galleryModal">
  <div class="gallery-box">
    <div class="pane-hdr">
      <span class="pane-title">参考预览与 UV 共享冲突诊断图</span>
      <button id="btnCloseGallery">关闭</button>
    </div>
    <div class="gallery-body" id="galleryBody"></div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
const STUDIO_DATA = __STUDIO_DATA_JSON__;

const state = {
  spec: JSON.parse(JSON.stringify(STUDIO_DATA.spec)),
  activeZone: Object.keys(STUDIO_DATA.safe_zones)[0] || "engine_deck",
  selectedIdx: (STUDIO_DATA.spec.decals && STUDIO_DATA.spec.decals.length) ? 0 : -1,
  thumbs: {},
  cam: { az: 0.68, el: 0.42, dist: 1.0, panX: 0, panY: 0 },
  drag3d: null,
  drag2d: null,
  view2d: { cx: 0, cy: 0, pxPerM: 120 },
};

const bbox = STUDIO_DATA.bbox;
const center3d = [
  (bbox.min[0] + bbox.max[0]) * 0.5,
  (bbox.min[1] + bbox.max[1]) * 0.5,
  (bbox.min[2] + bbox.max[2]) * 0.5,
];
const diag3d = Math.hypot(
  bbox.max[0] - bbox.min[0],
  bbox.max[1] - bbox.min[1],
  bbox.max[2] - bbox.min[2]
) || 6.0;
state.cam.dist = diag3d * 1.18;

// Preload embedded thumbnail images
for (const [key, uri] of Object.entries(STUDIO_DATA.decal_thumbs || {})) {
  if (!uri) continue;
  const img = new Image();
  img.onload = () => { state.thumbs[key] = img; draw2D(); };
  img.src = uri;
}

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove("show"), 2200);
}

// ---------- Helpers for Decal Bounds in Zone Tangent Space ----------
function resolveDecalBounds(d) {
  const zi = STUDIO_DATA.safe_zones[d.zone];
  if (Array.isArray(d.bounds) && d.bounds.length === 4) {
    return d.bounds.map(Number);
  }
  if (!zi) return [-0.5, 0.5, -0.5, 0.5];
  const sc = Number(d.scale ?? 0.90);
  const off = Array.isArray(d.offset) ? d.offset.map(Number) : [0, 0];
  const place = (d.placement || (d.shape === "circle" ? "safe_circle" : "safe_rect")).toLowerCase();
  if (place === "safe_circle" || d.shape === "circle" || d.shape === "ring") {
    const r = zi.safe_circle.max_radius * sc;
    const cu = zi.safe_circle.center_u + off[0];
    const cv = zi.safe_circle.center_v + off[1];
    return [cu - r, cu + r, cv - r, cv + r];
  }
  const sr = zi.safe_rect;
  const cu = 0.5 * (sr.u_min + sr.u_max) + off[0];
  const cv = 0.5 * (sr.v_min + sr.v_max) + off[1];
  const hw = 0.5 * sr.width * sc;
  const hh = 0.5 * sr.height * sc;
  return [cu - hw, cu + hw, cv - hh, cv + hh];
}

function uvToWorld3D(zi, u, v, lift = 0.03) {
  const f = zi.frame;
  const d = Array.isArray(f.depth_range) ? f.depth_range[1] : 0;
  return [
    f.t_u[0] * u + f.t_v[0] * v + f.n_proj[0] * (d + lift),
    f.t_u[1] * u + f.t_v[1] * v + f.n_proj[1] * (d + lift),
    f.t_u[2] * u + f.t_v[2] * v + f.n_proj[2] * (d + lift),
  ];
}

// ---------- 3D Canvas Renderer (Zero-CDN Painter's Algorithm) ----------
const cv3d = document.getElementById("cv3d");
const ctx3d = cv3d.getContext("2d");
const meshData = STUDIO_DATA.mesh;
const PART_COLORS = [
  [112, 132, 158], // body
  [136, 156, 184], // turret
  [92, 108, 128],  // gun
  [78, 90, 106],   // other
];

function project3D(p, W, H) {
  const ca = Math.cos(state.cam.az), sa = Math.sin(state.cam.az);
  const ce = Math.cos(state.cam.el), se = Math.sin(state.cam.el);
  const dx = p[0] - center3d[0];
  const dy = p[1] - center3d[1];
  const dz = p[2] - center3d[2];
  // Camera looking from (ca*ce, sa*ce, se) toward origin
  const right = [-sa, ca, 0];
  const up = [-ca * se, -sa * se, ce];
  const fwd = [ca * ce, sa * ce, se];
  const rx = dx * right[0] + dy * right[1] + dz * right[2];
  const ry = dx * up[0] + dy * up[1] + dz * up[2];
  const rz = dx * fwd[0] + dy * fwd[1] + dz * fwd[2];
  const zCam = state.cam.dist - rz;
  const fov = Math.min(W, H) * 0.92;
  const s = fov / Math.max(0.25, zCam);
  return [W * 0.5 + state.cam.panX + rx * s, H * 0.5 + state.cam.panY - ry * s, zCam];
}

function draw3D() {
  const rect = cv3d.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const W = Math.max(100, Math.floor(rect.width));
  const H = Math.max(100, Math.floor(rect.height));
  if (cv3d.width !== W * dpr || cv3d.height !== H * dpr) {
    cv3d.width = W * dpr; cv3d.height = H * dpr;
  }
  ctx3d.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx3d.fillStyle = "#0a0e14";
  ctx3d.fillRect(0, 0, W, H);

  // Subtle ground grid
  ctx3d.strokeStyle = "rgba(65,85,115,0.22)";
  ctx3d.lineWidth = 1;
  const gStep = Math.max(1, Math.round(diag3d / 8));
  const gHalf = gStep * 5;
  const gz = bbox.min[2];
  for (let i = -gHalf; i <= gHalf; i += gStep) {
    const a1 = project3D([center3d[0] + i, center3d[1] - gHalf, gz], W, H);
    const b1 = project3D([center3d[0] + i, center3d[1] + gHalf, gz], W, H);
    const a2 = project3D([center3d[0] - gHalf, center3d[1] + i, gz], W, H);
    const b2 = project3D([center3d[0] + gHalf, center3d[1] + i, gz], W, H);
    ctx3d.beginPath(); ctx3d.moveTo(a1[0], a1[1]); ctx3d.lineTo(b1[0], b1[1]);
    ctx3d.moveTo(a2[0], a2[1]); ctx3d.lineTo(b2[0], b2[1]); ctx3d.stroke();
  }

  // Transform vertices & depth-sort triangles
  const V = meshData.verts || [];
  const T = meshData.tris || [];
  const P = meshData.tri_parts || [];
  const nV = V.length / 3;
  const proj = new Float32Array(nV * 3);
  for (let i = 0; i < nV; i++) {
    const pr = project3D([V[i * 3], V[i * 3 + 1], V[i * 3 + 2]], W, H);
    proj[i * 3] = pr[0]; proj[i * 3 + 1] = pr[1]; proj[i * 3 + 2] = pr[2];
  }

  const light = [0.52, 0.38, 0.76];
  const drawList = [];
  const nT = T.length / 3;
  for (let i = 0; i < nT; i++) {
    const i0 = T[i * 3], i1 = T[i * 3 + 1], i2 = T[i * 3 + 2];
    const zAvg = (proj[i0 * 3 + 2] + proj[i1 * 3 + 2] + proj[i2 * 3 + 2]) / 3;
    if (zAvg < 0.25) continue;
    const x0 = V[i0 * 3], y0 = V[i0 * 3 + 1], z0 = V[i0 * 3 + 2];
    const ax = V[i1 * 3] - x0, ay = V[i1 * 3 + 1] - y0, az = V[i1 * 3 + 2] - z0;
    const bx = V[i2 * 3] - x0, by = V[i2 * 3 + 1] - y0, bz = V[i2 * 3 + 2] - z0;
    let nx = ay * bz - az * by, ny = az * bx - ax * bz, nz = ax * by - ay * bx;
    const nl = Math.hypot(nx, ny, nz) || 1;
    nx /= nl; ny /= nl; nz /= nl;
    const ndl = Math.abs(nx * light[0] + ny * light[1] + nz * light[2]);
    const shade = 0.28 + 0.72 * ndl;
    drawList.push({ i0, i1, i2, zAvg, shade, part: P[i] ?? 0 });
  }
  drawList.sort((a, b) => b.zAvg - a.zAvg);

  for (const t of drawList) {
    const base = PART_COLORS[t.part] || PART_COLORS[3];
    const r = Math.min(255, Math.round(base[0] * t.shade));
    const g = Math.min(255, Math.round(base[1] * t.shade));
    const b = Math.min(255, Math.round(base[2] * t.shade));
    ctx3d.fillStyle = `rgb(${r},${g},${b})`;
    ctx3d.beginPath();
    ctx3d.moveTo(proj[t.i0 * 3], proj[t.i0 * 3 + 1]);
    ctx3d.lineTo(proj[t.i1 * 3], proj[t.i1 * 3 + 1]);
    ctx3d.lineTo(proj[t.i2 * 3], proj[t.i2 * 3 + 1]);
    ctx3d.closePath();
    ctx3d.fill();
  }

  // Draw active zone safe_rect & safe_circle in 3D space
  const azi = STUDIO_DATA.safe_zones[state.activeZone];
  if (azi) {
    const sr = azi.safe_rect;
    const quad = [
      uvToWorld3D(azi, sr.u_min, sr.v_min, 0.04),
      uvToWorld3D(azi, sr.u_max, sr.v_min, 0.04),
      uvToWorld3D(azi, sr.u_max, sr.v_max, 0.04),
      uvToWorld3D(azi, sr.u_min, sr.v_max, 0.04),
    ].map(p => project3D(p, W, H));
    ctx3d.strokeStyle = "rgba(56,211,153,0.92)";
    ctx3d.fillStyle = "rgba(56,211,153,0.12)";
    ctx3d.lineWidth = 2;
    ctx3d.beginPath();
    quad.forEach((q, k) => k ? ctx3d.lineTo(q[0], q[1]) : ctx3d.moveTo(q[0], q[1]));
    ctx3d.closePath(); ctx3d.fill(); ctx3d.stroke();

    const sc = azi.safe_circle;
    ctx3d.strokeStyle = "rgba(74,184,240,0.9)";
    ctx3d.lineWidth = 1.6;
    ctx3d.beginPath();
    for (let k = 0; k <= 36; k++) {
      const a = (k / 36) * Math.PI * 2;
      const wp = uvToWorld3D(azi, sc.center_u + Math.cos(a) * sc.max_radius, sc.center_v + Math.sin(a) * sc.max_radius, 0.045);
      const q = project3D(wp, W, H);
      k ? ctx3d.lineTo(q[0], q[1]) : ctx3d.moveTo(q[0], q[1]);
    }
    ctx3d.stroke();
  }

  // Draw all decals' 3D projection frames
  (state.spec.decals || []).forEach((d, idx) => {
    const zi = STUDIO_DATA.safe_zones[d.zone];
    if (!zi) return;
    const [u0, u1, v0, v1] = resolveDecalBounds(d);
    const isSel = (idx === state.selectedIdx);
    const isCurZone = (d.zone === state.activeZone);
    const lift = isSel ? 0.08 : 0.055;
    ctx3d.strokeStyle = isSel ? "#ffb732" : (isCurZone ? "#ff6b9d" : "rgba(255,210,120,0.45)");
    ctx3d.fillStyle = isSel ? "rgba(255,183,50,0.26)" : "rgba(255,107,157,0.12)";
    ctx3d.lineWidth = isSel ? 2.5 : 1.4;
    ctx3d.beginPath();
    if (d.shape === "circle" || d.shape === "ring") {
      const cu = 0.5 * (u0 + u1), cv = 0.5 * (v0 + v1), r = 0.5 * Math.min(u1 - u0, v1 - v0);
      for (let k = 0; k <= 32; k++) {
        const a = (k / 32) * Math.PI * 2;
        const q = project3D(uvToWorld3D(zi, cu + Math.cos(a) * r, cv + Math.sin(a) * r, lift), W, H);
        k ? ctx3d.lineTo(q[0], q[1]) : ctx3d.moveTo(q[0], q[1]);
      }
    } else {
      const pts = [
        uvToWorld3D(zi, u0, v0, lift), uvToWorld3D(zi, u1, v0, lift),
        uvToWorld3D(zi, u1, v1, lift), uvToWorld3D(zi, u0, v1, lift),
      ].map(p => project3D(p, W, H));
      pts.forEach((q, k) => k ? ctx3d.lineTo(q[0], q[1]) : ctx3d.moveTo(q[0], q[1]));
    }
    ctx3d.closePath(); ctx3d.fill(); ctx3d.stroke();
    if (isSel) {
      const cp = project3D(uvToWorld3D(zi, 0.5 * (u0 + u1), 0.5 * (v0 + v1), lift + 0.05), W, H);
      ctx3d.fillStyle = "#ffe09a";
      ctx3d.font = "bold 11px Segoe UI";
      ctx3d.fillText(d.id || `decal_${idx}`, cp[0] + 6, cp[1] - 4);
    }
  });

  document.getElementById("camInfo").textContent =
    `az=${Math.round(state.cam.az * 180 / Math.PI)}° el=${Math.round(state.cam.el * 180 / Math.PI)}°`;
}

// ---------- 2D Metric Tangent-Plane Canvas Editor ----------
const cv2d = document.getElementById("cv2d");
const ctx2d = cv2d.getContext("2d");

function uvToPx2D(u, v, W, H) {
  return [
    W * 0.5 + (u - state.view2d.cx) * state.view2d.pxPerM,
    H * 0.5 - (v - state.view2d.cy) * state.view2d.pxPerM,
  ];
}
function pxToUv2D(x, y, W, H) {
  return [
    state.view2d.cx + (x - W * 0.5) / state.view2d.pxPerM,
    state.view2d.cy - (y - H * 0.5) / state.view2d.pxPerM,
  ];
}

function fit2DToZone() {
  const zi = STUDIO_DATA.safe_zones[state.activeZone];
  if (!zi) return;
  const vb = zi.valid_bbox || zi.safe_rect;
  const rect = cv2d.parentElement.getBoundingClientRect();
  const W = Math.max(200, rect.width), H = Math.max(200, rect.height);
  state.view2d.cx = 0.5 * (vb.u_min + vb.u_max);
  state.view2d.cy = 0.5 * (vb.v_min + vb.v_max);
  const spanU = Math.max(0.5, (vb.u_max - vb.u_min) * 1.38);
  const spanV = Math.max(0.5, (vb.v_max - vb.v_min) * 1.38);
  state.view2d.pxPerM = Math.min(W / spanU, H / spanV);
}

function draw2D() {
  const rect = cv2d.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const W = Math.max(100, Math.floor(rect.width));
  const H = Math.max(100, Math.floor(rect.height));
  if (cv2d.width !== W * dpr || cv2d.height !== H * dpr) {
    cv2d.width = W * dpr; cv2d.height = H * dpr;
  }
  ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx2d.fillStyle = "#0b1018";
  ctx2d.fillRect(0, 0, W, H);

  const zi = STUDIO_DATA.safe_zones[state.activeZone];
  if (!zi) return;

  // Metric ruler grid (0.25m minor, 0.5m major)
  const [uMinV, vMaxV] = pxToUv2D(0, 0, W, H);
  const [uMaxV, vMinV] = pxToUv2D(W, H, W, H);
  const step = state.view2d.pxPerM > 140 ? 0.25 : 0.5;
  ctx2d.font = "10px Consolas, monospace";
  for (let u = Math.floor(uMinV / step) * step; u <= uMaxV; u += step) {
    const [px] = uvToPx2D(u, 0, W, H);
    const major = Math.abs(Math.round(u * 2) - u * 2) < 0.01;
    ctx2d.strokeStyle = major ? "rgba(110,140,180,0.24)" : "rgba(80,105,140,0.12)";
    ctx2d.beginPath(); ctx2d.moveTo(px, 0); ctx2d.lineTo(px, H); ctx2d.stroke();
    if (major) { ctx2d.fillStyle = "#627691"; ctx2d.fillText(`${u.toFixed(1)}m`, px + 2, 12); }
  }
  for (let v = Math.floor(vMinV / step) * step; v <= vMaxV; v += step) {
    const [, py] = uvToPx2D(0, v, W, H);
    const major = Math.abs(Math.round(v * 2) - v * 2) < 0.01;
    ctx2d.strokeStyle = major ? "rgba(110,140,180,0.24)" : "rgba(80,105,140,0.12)";
    ctx2d.beginPath(); ctx2d.moveTo(0, py); ctx2d.lineTo(W, py); ctx2d.stroke();
    if (major) { ctx2d.fillStyle = "#627691"; ctx2d.fillText(`${v.toFixed(1)}m`, 4, py - 3); }
  }

  // valid_bbox
  if (zi.valid_bbox) {
    const vb = zi.valid_bbox;
    const [x0, y1] = uvToPx2D(vb.u_min, vb.v_max, W, H);
    const [x1, y0] = uvToPx2D(vb.u_max, vb.v_min, W, H);
    ctx2d.save();
    ctx2d.setLineDash([5, 4]);
    ctx2d.strokeStyle = "rgba(148,163,184,0.45)";
    ctx2d.fillStyle = "rgba(30,41,59,0.28)";
    ctx2d.fillRect(x0, y1, x1 - x0, y0 - y1);
    ctx2d.strokeRect(x0, y1, x1 - x0, y0 - y1);
    ctx2d.restore();
  }

  // safe_rect (emerald)
  const sr = zi.safe_rect;
  const [sx0, sy1] = uvToPx2D(sr.u_min, sr.v_max, W, H);
  const [sx1, sy0] = uvToPx2D(sr.u_max, sr.v_min, W, H);
  ctx2d.save();
  ctx2d.setLineDash([6, 3]);
  ctx2d.strokeStyle = "#38d399";
  ctx2d.fillStyle = "rgba(56,211,153,0.08)";
  ctx2d.lineWidth = 1.6;
  ctx2d.fillRect(sx0, sy1, sx1 - sx0, sy0 - sy1);
  ctx2d.strokeRect(sx0, sy1, sx1 - sx0, sy0 - sy1);
  ctx2d.fillStyle = "#38d399";
  ctx2d.fillText(`safe_rect ${sr.width.toFixed(2)}×${sr.height.toFixed(2)}m`, sx0 + 4, sy1 + 13);
  ctx2d.restore();

  // safe_circle (cyan)
  const sc = zi.safe_circle;
  const [ccx, ccy] = uvToPx2D(sc.center_u, sc.center_v, W, H);
  const ccr = sc.max_radius * state.view2d.pxPerM;
  ctx2d.save();
  ctx2d.setLineDash([4, 4]);
  ctx2d.strokeStyle = "#4ab8f0";
  ctx2d.lineWidth = 1.5;
  ctx2d.beginPath(); ctx2d.arc(ccx, ccy, ccr, 0, Math.PI * 2); ctx2d.stroke();
  ctx2d.fillStyle = "#4ab8f0";
  ctx2d.fillText(`safe_circle R=${sc.max_radius.toFixed(2)}m`, ccx - ccr + 4, ccy - 4);
  ctx2d.restore();

  // Draw decals belonging to activeZone sorted by z_order
  const zoneDecals = (state.spec.decals || [])
    .map((d, idx) => ({ d, idx }))
    .filter(o => o.d.zone === state.activeZone)
    .sort((a, b) => (Number(a.d.z_order ?? 10) - Number(b.d.z_order ?? 10)));

  let outWarn = false;
  for (const { d, idx } of zoneDecals) {
    const [u0, u1, v0, v1] = resolveDecalBounds(d);
    const [x0, y1] = uvToPx2D(u0, v1, W, H);
    const [x1, y0] = uvToPx2D(u1, v0, W, H);
    const dw = x1 - x0, dh = y0 - y1;
    const cx = 0.5 * (x0 + x1), cy = 0.5 * (y0 + y1);
    const isSel = (idx === state.selectedIdx);

    const outOfSafe = (u0 < sr.u_min - 0.02 || u1 > sr.u_max + 0.02 || v0 < sr.v_min - 0.02 || v1 > sr.v_max + 0.02);
    if (isSel && outOfSafe) outWarn = true;

    ctx2d.save();
    ctx2d.translate(cx, cy);
    ctx2d.rotate((-Number(d.rotation_deg || 0)) * Math.PI / 180);
    ctx2d.globalAlpha = Number(d.opacity ?? 1.0);

    if (d.shape === "circle" || d.shape === "ring") {
      ctx2d.beginPath();
      ctx2d.arc(0, 0, 0.5 * Math.min(dw, dh), 0, Math.PI * 2);
      ctx2d.clip();
    }

    const th = state.thumbs[d.id] || state.thumbs[d.image];
    if (th) {
      ctx2d.save();
      ctx2d.scale(d.flip_x ? -1 : 1, d.flip_y ? -1 : 1);
      ctx2d.drawImage(th, -dw * 0.5, -dh * 0.5, dw, dh);
      ctx2d.restore();
    } else {
      ctx2d.fillStyle = isSel ? "rgba(255,183,50,0.28)" : "rgba(74,184,240,0.22)";
      ctx2d.fillRect(-dw * 0.5, -dh * 0.5, dw, dh);
    }
    ctx2d.restore();

    // Frame + handles
    ctx2d.strokeStyle = isSel ? (outOfSafe ? "#f45b69" : "#ffb732") : "#8ec5fc";
    ctx2d.lineWidth = isSel ? 2.2 : 1.3;
    if (d.shape === "circle" || d.shape === "ring") {
      ctx2d.beginPath();
      ctx2d.arc(cx, cy, 0.5 * Math.min(dw, dh), 0, Math.PI * 2);
      ctx2d.stroke();
    } else {
      ctx2d.strokeRect(x0, y1, dw, dh);
    }

    ctx2d.fillStyle = isSel ? "#ffe09a" : "#cfe6ff";
    ctx2d.font = "bold 11px Segoe UI";
    ctx2d.fillText(`${d.id} (${(u1 - u0).toFixed(2)}×${(v1 - v0).toFixed(2)}m)`, x0 + 4, y1 - 5);

    if (isSel) {
      const hs = 6;
      ctx2d.fillStyle = "#ffb732";
      for (const [hx, hy] of [[x0, y1], [x1, y1], [x1, y0], [x0, y0]]) {
        ctx2d.fillRect(hx - hs, hy - hs, hs * 2, hs * 2);
      }
    }
  }

  const wEl = document.getElementById("warn2d");
  if (outWarn) {
    wEl.textContent = "注意: 选中贴花超出 safe_rect，可能触碰遮挡/边角";
    wEl.style.color = "var(--warn)";
  } else {
    wEl.textContent = `区域 ${state.activeZone} · 面积 ${zi.valid_area_m2}m²`;
    wEl.style.color = "var(--ok)";
  }
  document.getElementById("zoneSafeBadge").textContent = `${state.activeZone} (${zi.target})`;
}

// ---------- 3D Mouse Controls ----------
cv3d.addEventListener("mousedown", e => {
  state.drag3d = { btn: e.button, shift: e.shiftKey, x: e.clientX, y: e.clientY, az: state.cam.az, el: state.cam.el, px: state.cam.panX, py: state.cam.panY };
});
cv3d.addEventListener("contextmenu", e => e.preventDefault());
window.addEventListener("mousemove", e => {
  if (state.drag3d) {
    const dx = e.clientX - state.drag3d.x, dy = e.clientY - state.drag3d.y;
    if (state.drag3d.btn === 2 || state.drag3d.shift) {
      state.cam.panX = state.drag3d.px + dx;
      state.cam.panY = state.drag3d.py + dy;
    } else {
      state.cam.az = state.drag3d.az - dx * 0.008;
      state.cam.el = Math.max(-1.48, Math.min(1.48, state.drag3d.el + dy * 0.008));
    }
    draw3D();
  }
  if (state.drag2d) {
    const rect = cv2d.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const [u, v] = pxToUv2D(mx, my, rect.width, rect.height);
    const d = state.spec.decals[state.drag2d.idx];
    const b0 = state.drag2d.origBounds;
    if (state.drag2d.mode === "move") {
      const du = u - state.drag2d.startU, dv = v - state.drag2d.startV;
      d.placement = "bounds";
      d.bounds = [b0[0] + du, b0[1] + du, b0[2] + dv, b0[3] + dv].map(n => Number(n.toFixed(4)));
    } else {
      let [u0, u1, v0, v1] = b0;
      const h = state.drag2d.mode;
      if (h.includes("l")) u0 = Math.min(u1 - 0.06, u);
      if (h.includes("r")) u1 = Math.max(u0 + 0.06, u);
      if (h.includes("b")) v0 = Math.min(v1 - 0.06, v);
      if (h.includes("t")) v1 = Math.max(v0 + 0.06, v);
      if (d.shape === "circle" || d.shape === "ring") {
        const s = Math.max(0.08, Math.min(u1 - u0, v1 - v0));
        const cu = 0.5 * (b0[0] + b0[1]), cv = 0.5 * (b0[2] + b0[3]);
        u0 = cu - s * 0.5; u1 = cu + s * 0.5; v0 = cv - s * 0.5; v1 = cv + s * 0.5;
      }
      d.placement = "bounds";
      d.bounds = [u0, u1, v0, v1].map(n => Number(n.toFixed(4)));
    }
    syncInspectorFields();
    draw2D(); draw3D();
  }
});
window.addEventListener("mouseup", () => { state.drag3d = null; state.drag2d = null; });
cv3d.addEventListener("wheel", e => {
  e.preventDefault();
  state.cam.dist = Math.max(diag3d * 0.35, Math.min(diag3d * 3.5, state.cam.dist * (e.deltaY > 0 ? 1.09 : 0.92)));
  draw3D();
}, { passive: false });

// ---------- 2D Mouse Drag / Resize ----------
cv2d.addEventListener("mousemove", e => {
  const rect = cv2d.getBoundingClientRect();
  const [u, v] = pxToUv2D(e.clientX - rect.left, e.clientY - rect.top, rect.width, rect.height);
  document.getElementById("cursor2d").textContent = `u=${u.toFixed(3)}m, v=${v.toFixed(3)}m`;
});
cv2d.addEventListener("mousedown", e => {
  const rect = cv2d.getBoundingClientRect();
  const mx = e.clientX - rect.left, my = e.clientY - rect.top;
  const [u, v] = pxToUv2D(mx, my, rect.width, rect.height);
  const zoneDecals = (state.spec.decals || [])
    .map((d, idx) => ({ d, idx }))
    .filter(o => o.d.zone === state.activeZone)
    .sort((a, b) => (Number(b.d.z_order ?? 10) - Number(a.d.z_order ?? 10)));

  // Check selected decal resize handles first
  if (state.selectedIdx >= 0 && state.spec.decals[state.selectedIdx]?.zone === state.activeZone) {
    const b = resolveDecalBounds(state.spec.decals[state.selectedIdx]);
    const [x0, y1] = uvToPx2D(b[0], b[3], rect.width, rect.height);
    const [x1, y0] = uvToPx2D(b[1], b[2], rect.width, rect.height);
    const handles = [["lt", x0, y1], ["rt", x1, y1], ["rb", x1, y0], ["lb", x0, y0]];
    for (const [hk, hx, hy] of handles) {
      if (Math.hypot(mx - hx, my - hy) <= 10) {
        state.drag2d = { idx: state.selectedIdx, mode: hk, startU: u, startV: v, origBounds: b };
        return;
      }
    }
  }
  for (const { d, idx } of zoneDecals) {
    const b = resolveDecalBounds(d);
    if (u >= b[0] && u <= b[1] && v >= b[2] && v <= b[3]) {
      state.selectedIdx = idx;
      state.drag2d = { idx, mode: "move", startU: u, startV: v, origBounds: b };
      renderDecalList(); syncInspectorFields(); draw2D(); draw3D();
      return;
    }
  }
});

// ---------- UI Wiring ----------
function initUI() {
  document.getElementById("hdrType").textContent = (STUDIO_DATA.vehicle_type || "ground").toUpperCase();
  document.getElementById("hdrTris").textContent = `3D 网格 ${meshData.rendered_tris || 0}/${meshData.source_tris || 0} tris`;

  const selStyle = document.getElementById("selStyle");
  for (const [k, v] of Object.entries(STUDIO_DATA.livery_styles)) {
    const o = document.createElement("option");
    o.value = k; o.textContent = `${k} · ${v.label}`;
    selStyle.appendChild(o);
  }
  selStyle.value = state.spec.style || "itasha_clean";
  selStyle.onchange = () => { state.spec.style = selStyle.value; updateSpecPreview(); };

  const selPbr = document.getElementById("selPbr");
  for (const [k, v] of Object.entries(STUDIO_DATA.pbr_presets)) {
    const o = document.createElement("option");
    o.value = k; o.textContent = `${k} · ${v.label}`;
    selPbr.appendChild(o);
  }
  selPbr.value = state.spec.pbr_preset || "gloss_porcelain";
  selPbr.onchange = () => { state.spec.pbr_preset = selPbr.value; updateSpecPreview(); };

  const zp = document.getElementById("zonePills");
  const edZone = document.getElementById("edZone");
  zp.innerHTML = ""; edZone.innerHTML = "";
  for (const [zn, zi] of Object.entries(STUDIO_DATA.safe_zones)) {
    const b = document.createElement("button");
    b.className = "zone-pill" + (zn === state.activeZone ? " active" : "");
    b.textContent = `${zn} (${zi.valid_area_m2}m²)`;
    b.onclick = () => selectZone(zn);
    b.dataset.zone = zn;
    zp.appendChild(b);

    const op = document.createElement("option");
    op.value = zn; op.textContent = `${zn} [${zi.target}]`;
    edZone.appendChild(op);
  }

  // Camera presets
  const CAM_PRESETS = {
    fl: [0.68, 0.36], rr: [-2.46, 0.38], top: [-1.57, 1.46],
    left: [1.57, 0.08], right: [-1.57, 0.08], front: [0.0, 0.14],
  };
  document.querySelectorAll("[data-cam]").forEach(btn => {
    btn.onclick = () => {
      const p = CAM_PRESETS[btn.dataset.cam];
      state.cam.az = p[0]; state.cam.el = p[1]; state.cam.panX = 0; state.cam.panY = 0;
      draw3D();
    };
  });

  // Gallery button
  if ((STUDIO_DATA.gallery || []).length > 0) {
    const bg = document.getElementById("btnGallery");
    bg.style.display = "inline-block";
    const gb = document.getElementById("galleryBody");
    STUDIO_DATA.gallery.forEach(g => {
      const box = document.createElement("div");
      box.innerHTML = `<div style="margin-bottom:4px;font-size:12px;color:#b8d0ec">${g.title}</div><img src="${g.uri}">`;
      gb.appendChild(box);
    });
    bg.onclick = () => document.getElementById("galleryModal").classList.add("open");
    document.getElementById("btnCloseGallery").onclick = () => document.getElementById("galleryModal").classList.remove("open");
  }

  document.getElementById("btnSnapRect").onclick = () => {
    const d = state.spec.decals[state.selectedIdx];
    const zi = STUDIO_DATA.safe_zones[state.activeZone];
    if (!d || !zi) return;
    d.zone = state.activeZone; d.target = zi.target; d.placement = "bounds";
    d.bounds = [zi.safe_rect.u_min, zi.safe_rect.u_max, zi.safe_rect.v_min, zi.safe_rect.v_max];
    syncInspectorFields(); draw2D(); draw3D(); toast("已对齐至 safe_rect");
  };
  document.getElementById("btnSnapCircle").onclick = () => {
    const d = state.spec.decals[state.selectedIdx];
    const zi = STUDIO_DATA.safe_zones[state.activeZone];
    if (!d || !zi) return;
    const sc = zi.safe_circle; const r = sc.max_radius * 0.92;
    d.zone = state.activeZone; d.target = zi.target; d.placement = "bounds";
    d.bounds = [sc.center_u - r, sc.center_u + r, sc.center_v - r, sc.center_v + r].map(n => Number(n.toFixed(4)));
    syncInspectorFields(); draw2D(); draw3D(); toast("已居中对齐至 safe_circle");
  };

  document.getElementById("btnAddDecal").onclick = () => {
    const zi = STUDIO_DATA.safe_zones[state.activeZone];
    const sr = zi ? zi.safe_rect : { u_min: -0.5, u_max: 0.5, v_min: -0.5, v_max: 0.5 };
    state.spec.decals = state.spec.decals || [];
    const idx = state.spec.decals.length;
    state.spec.decals.push({
      id: `decal_${idx + 1}`,
      zone: state.activeZone,
      target: zi ? zi.target : "body",
      shape: "soft_rect",
      placement: "bounds",
      bounds: [sr.u_min, sr.u_max, sr.v_min, sr.v_max],
      scale: 0.92, rotation_deg: 0, feather: 0.18, opacity: 1.0, z_order: 20 + idx,
      image: "",
    });
    state.selectedIdx = idx;
    renderDecalList(); syncInspectorFields(); draw2D(); draw3D();
  };
  document.getElementById("btnDupDecal").onclick = () => {
    if (state.selectedIdx < 0) return;
    const cp = JSON.parse(JSON.stringify(state.spec.decals[state.selectedIdx]));
    cp.id = cp.id + "_copy";
    state.spec.decals.push(cp);
    state.selectedIdx = state.spec.decals.length - 1;
    renderDecalList(); syncInspectorFields(); draw2D(); draw3D();
  };
  document.getElementById("btnDelDecal").onclick = () => {
    if (state.selectedIdx < 0) return;
    state.spec.decals.splice(state.selectedIdx, 1);
    state.selectedIdx = Math.min(state.selectedIdx, state.spec.decals.length - 1);
    renderDecalList(); syncInspectorFields(); draw2D(); draw3D();
  };

  // Property editors
  const bind = (id, fn) => { document.getElementById(id).oninput = fn; document.getElementById(id).onchange = fn; };
  bind("edId", () => { const d = curD(); if (!d) return; d.id = document.getElementById("edId").value.trim() || d.id; renderDecalList(); updateSpecPreview(); draw2D(); draw3D(); });
  bind("edZone", () => { const d = curD(); if (!d) return; d.zone = document.getElementById("edZone").value; const zi = STUDIO_DATA.safe_zones[d.zone]; if (zi) d.target = zi.target; selectZone(d.zone); renderDecalList(); });
  bind("edShape", () => { const d = curD(); if (!d) return; d.shape = document.getElementById("edShape").value; updateSpecPreview(); draw2D(); draw3D(); });
  bind("edPlacement", () => { const d = curD(); if (!d) return; d.placement = document.getElementById("edPlacement").value; if (d.placement !== "bounds") delete d.bounds; else d.bounds = resolveDecalBounds(d); syncInspectorFields(); draw2D(); draw3D(); });
  ["edU0", "edU1", "edV0", "edV1"].forEach((id, k) => bind(id, () => {
    const d = curD(); if (!d) return;
    const b = resolveDecalBounds(d); b[k] = Number(document.getElementById(id).value);
    d.placement = "bounds"; d.bounds = b;
    updateSpecPreview(); draw2D(); draw3D();
  }));
  bind("edScale", () => { const d = curD(); if (!d) return; d.scale = Number(document.getElementById("edScale").value); updateSpecPreview(); draw2D(); draw3D(); });
  bind("edRot", () => { const d = curD(); if (!d) return; d.rotation_deg = Number(document.getElementById("edRot").value); updateSpecPreview(); draw2D(); draw3D(); });
  bind("edFeather", () => { const d = curD(); if (!d) return; d.feather = Number(document.getElementById("edFeather").value); updateSpecPreview(); });
  bind("edZ", () => { const d = curD(); if (!d) return; d.z_order = Number(document.getElementById("edZ").value); updateSpecPreview(); draw2D(); });
  bind("edImage", () => { const d = curD(); if (!d) return; d.image = document.getElementById("edImage").value; updateSpecPreview(); });
  bind("edFlipX", () => { const d = curD(); if (!d) return; d.flip_x = document.getElementById("edFlipX").checked; updateSpecPreview(); draw2D(); });
  bind("edFlipY", () => { const d = curD(); if (!d) return; d.flip_y = document.getElementById("edFlipY").checked; updateSpecPreview(); draw2D(); });
  bind("edAllowMirror", () => { const d = curD(); if (!d) return; d.allow_lr_mirror = document.getElementById("edAllowMirror").checked; updateSpecPreview(); });
  bind("edAllowConf", () => { const d = curD(); if (!d) return; d.allow_uv_conflict = document.getElementById("edAllowConf").checked; updateSpecPreview(); });
  document.getElementById("edFilePick").onchange = e => {
    const f = e.target.files[0]; const d = curD();
    if (!f || !d) return;
    const rd = new FileReader();
    rd.onload = () => {
      const im = new Image();
      im.onload = () => { state.thumbs[d.id] = im; draw2D(); };
      im.src = rd.result;
    };
    rd.readAsDataURL(f);
  };

  document.getElementById("btnExport").onclick = () => {
    const blob = new Blob([JSON.stringify(state.spec, null, 2)], { type: "application/json;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "skin_spec.json";
    a.click();
    toast("已导出 skin_spec.json");
  };
  document.getElementById("btnCopyCmd").onclick = async () => {
    const cmd = STUDIO_DATA.bake_command;
    try { await navigator.clipboard.writeText(cmd); toast("已复制增量烘焙命令"); }
    catch { prompt("复制以下命令运行增量烘焙与预览:", cmd); }
  };

  if (state.selectedIdx >= 0 && state.spec.decals[state.selectedIdx]?.zone) {
    state.activeZone = state.spec.decals[state.selectedIdx].zone;
  }
  selectZone(state.activeZone);
  renderDecalList();
  syncInspectorFields();
  window.addEventListener("resize", () => { fit2DToZone(); draw2D(); draw3D(); });
}

function curD() { return (state.selectedIdx >= 0 && state.spec.decals) ? state.spec.decals[state.selectedIdx] : null; }

function selectZone(zn) {
  state.activeZone = zn;
  document.querySelectorAll(".zone-pill").forEach(b => b.classList.toggle("active", b.dataset.zone === zn));
  fit2DToZone();
  draw2D(); draw3D();
}

function renderDecalList() {
  const list = document.getElementById("decalList");
  const decals = state.spec.decals || [];
  document.getElementById("decalCount").textContent = decals.length;
  list.innerHTML = "";
  decals.forEach((d, idx) => {
    const el = document.createElement("div");
    el.className = "decal-item" + (idx === state.selectedIdx ? " sel" : "");
    el.innerHTML = `<div><strong>${d.id}</strong><div class="decal-meta">${d.zone} · ${d.shape || "soft_rect"}</div></div><span class="badge">z=${d.z_order ?? 10}</span>`;
    el.onclick = () => {
      state.selectedIdx = idx;
      if (d.zone && STUDIO_DATA.safe_zones[d.zone]) selectZone(d.zone);
      renderDecalList(); syncInspectorFields(); draw2D(); draw3D();
    };
    list.appendChild(el);
  });
}

function syncInspectorFields() {
  const ed = document.getElementById("decalEditor");
  const d = curD();
  if (!d) { ed.style.display = "none"; updateSpecPreview(); return; }
  ed.style.display = "flex";
  document.getElementById("edZoneTag").textContent = d.zone || "";
  document.getElementById("edId").value = d.id || "";
  document.getElementById("edZone").value = d.zone || state.activeZone;
  document.getElementById("edShape").value = d.shape || "soft_rect";
  document.getElementById("edPlacement").value = d.placement || (Array.isArray(d.bounds) ? "bounds" : "safe_rect");
  const b = resolveDecalBounds(d);
  document.getElementById("edU0").value = Number(b[0]).toFixed(3);
  document.getElementById("edU1").value = Number(b[1]).toFixed(3);
  document.getElementById("edV0").value = Number(b[2]).toFixed(3);
  document.getElementById("edV1").value = Number(b[3]).toFixed(3);
  document.getElementById("edScale").value = d.scale ?? 0.90;
  document.getElementById("edRot").value = d.rotation_deg ?? 0;
  document.getElementById("edFeather").value = d.feather ?? 0.18;
  document.getElementById("edZ").value = d.z_order ?? 10;
  document.getElementById("edImage").value = d.image || "";
  document.getElementById("edFlipX").checked = !!d.flip_x;
  document.getElementById("edFlipY").checked = !!d.flip_y;
  document.getElementById("edAllowMirror").checked = !!d.allow_lr_mirror;
  document.getElementById("edAllowConf").checked = !!d.allow_uv_conflict;
  updateSpecPreview();
}

function updateSpecPreview() {
  const d = curD();
  const obj = d ? d : { style: state.spec.style, pbr_preset: state.spec.pbr_preset, decals: (state.spec.decals || []).length };
  document.getElementById("specPreview").textContent = JSON.stringify(obj, null, 2);
}

initUI();
</script>
</body>
</html>
"""


def export_studio_html(
    out_html_path, spec_path=None, profile_path=None,
    final_dir=None, render_dir=None, max_tris=2200
):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_skin_toolkit import list_livery_styles, list_pbr_presets

    spec = None
    if spec_path and os.path.isfile(spec_path):
        spec = json.loads(Path(spec_path).read_text(encoding="utf-8-sig"))
        if not profile_path:
            profile_path = spec.get("profile_path")
    if not profile_path or not os.path.isfile(profile_path):
        raise SystemExit(f"ERROR: vehicle_profile.json not found: {profile_path}")

    prof = json.loads(Path(profile_path).read_text(encoding="utf-8-sig"))
    unit_id = prof["unit_id"]
    vtype = prof.get("vehicle_type", "ground")

    if spec is None:
        spec = {
            "schema_version": "1.0",
            "unit_id": unit_id,
            "vehicle_type": vtype,
            "skin_name": f"{unit_id}_custom",
            "profile_path": str(Path(profile_path).resolve()),
            "style": "itasha_clean",
            "pbr_preset": "air_itasha_silk" if vtype == "air" else "gloss_porcelain",
            "base_coat": {"pattern": "auto", "protect_uv_conflicts": True},
            "preserve_native_regions": [],
            "decals": [],
        }

    mesh = _extract_gltf_mesh_for_canvas(prof["gltf_path"], prof, max_tris=int(max_tris))

    decal_thumbs = {}
    prep_decals_dir = Path(prof["bake_dir"]) / f"spec_{spec.get('skin_name', 'custom')}" / "_prepared_decals"
    alt_prep_dir = (Path(spec_path).resolve().parent / "bake" / "_prepared_decals") if spec_path else None
    for idx_d, d in enumerate(spec.get("decals") or []):
        img_p = d.get("image")
        did = d.get("id")
        if not (img_p and os.path.isfile(img_p)) and did:
            # Fallback to baked vector text/mark thumbnail in _prepared_decals/
            for pdir in (alt_prep_dir, prep_decals_dir):
                if pdir and pdir.is_dir():
                    hits = sorted(pdir.glob(f"*_{did}_src_c.png"))
                    if hits:
                        img_p = str(hits[0])
                        break
        if img_p and os.path.isfile(img_p):
            uri = _encode_thumb_data_uri(img_p, max_dim=384, preserve_alpha=True)
            if uri:
                if did:
                    decal_thumbs[did] = uri
                decal_thumbs[img_p] = uri

    gallery = []
    if render_dir and os.path.isdir(render_dir):
        p6 = Path(render_dir) / f"{unit_id}_6view.png"
        if p6.is_file():
            u = _encode_thumb_data_uri(str(p6), max_dim=1024, preserve_alpha=False)
            if u:
                gallery.append({"title": f"6-View Preview ({p6.name})", "uri": u})
    if final_dir and os.path.isdir(final_dir):
        diag_dir = Path(final_dir) / "_diagnostics"
        if diag_dir.is_dir():
            for dp in sorted(diag_dir.glob("*_conflict_diag.png")):
                u = _encode_thumb_data_uri(str(dp), max_dim=900, preserve_alpha=False)
                if u:
                    gallery.append({"title": f"UV Conflict Diagnostic ({dp.name})", "uri": u})

    spec_arg = str(Path(spec_path).resolve()) if spec_path else "skin_spec.json"
    scripts_dir = str(Path(__file__).resolve().parent)
    bake_cmd = (
        f'python "{scripts_dir}\\bake_wt_skin.py" --spec "{spec_arg}" --brief ; '
        f'python "{scripts_dir}\\compose_wt_skin.py" --spec "{spec_arg}" --render-preview --brief'
    )

    payload = {
        "unit_id": unit_id,
        "vehicle_type": vtype,
        "bbox": prof["bbox"],
        "safe_zones": prof.get("safe_zones") or {},
        "spec": spec,
        "mesh": mesh,
        "decal_thumbs": decal_thumbs,
        "gallery": gallery,
        "livery_styles": list_livery_styles(),
        "pbr_presets": list_pbr_presets(),
        "bake_command": bake_cmd,
    }

    html = (
        HTML_TEMPLATE
        .replace("__UNIT_ID__", unit_id)
        .replace("__STUDIO_DATA_JSON__", json.dumps(payload, ensure_ascii=False))
    )
    out_p = Path(out_html_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(html, encoding="utf-8")
    return {
        "ok": True,
        "studio_html": str(out_p),
        "size_kb": round(out_p.stat().st_size / 1024.0, 1),
        "rendered_tris": mesh.get("rendered_tris", 0),
        "source_tris": mesh.get("source_tris", 0),
        "zones": len(payload["safe_zones"]),
        "decals": len(spec.get("decals") or []),
        "thumbs": len(decal_thumbs),
    }


def main():
    ap = argparse.ArgumentParser(description="Export standalone offline 3D/2D interactive livery positioning studio HTML.")
    ap.add_argument("--spec", default=None, help="Path to skin_spec.json")
    ap.add_argument("--profile", default=None, help="Path to vehicle_profile.json (auto-read from --spec if omitted)")
    ap.add_argument("--final-dir", default=None, help="Optional final_png dir (to embed UV conflict diagnostic maps)")
    ap.add_argument("--render-dir", default=None, help="Optional renders dir (to embed 6-view preview)")
    ap.add_argument("--out", default=None, help="Output HTML path (defaults to <spec_dir>/studio_preview.html)")
    ap.add_argument("--max-tris", type=int, default=2200, help="Max 3D mesh triangles embedded for 60FPS canvas preview")
    ap.add_argument("--brief", action="store_true", help="Compact JSON receipt output")
    args = ap.parse_args()

    if not args.spec and not args.profile:
        raise SystemExit("ERROR: Provide --spec or --profile.")

    if args.out:
        out_p = args.out
    elif args.spec:
        out_p = str(Path(args.spec).resolve().parent / "studio_preview.html")
    else:
        out_p = str(Path(args.profile).resolve().parent / "studio_preview.html")

    res = export_studio_html(
        out_p, spec_path=args.spec, profile_path=args.profile,
        final_dir=args.final_dir, render_dir=args.render_dir, max_tris=args.max_tris,
    )
    if args.brief:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(f"STUDIO_PREVIEW_READY: {res['studio_html']} ({res['size_kb']} KB, {res['rendered_tris']} tris, {res['zones']} zones, {res['decals']} decals)")


if __name__ == "__main__":
    main()
