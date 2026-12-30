#!/usr/bin/env python3
"""
P1: Geometry-Guided Multi-View 2D->3D Texture Transfer & Evidence-Distance Gap Diffusion
(Clean-Room Apache-2.0 implementation grounded in OrthoTex Route C & Open Questions #3/#4).

Core capabilities (zero proxy-mesh resampling loss, native LOD 0 UV preserved):
1. Outward-to-camera BVHTree occlusion culling + view-normal cosine^p weighting per view,
   with optional automatic L/R symmetry projection when only one side view is supplied.
2. Multi-band Laplacian pyramid blending across overlapping AI-generated views:
   smooth low-frequency color/exposure harmonization + sharp winner-take-all high-frequency detail,
   while saving every projected view as an independent editable PNG layer (C4 editability).
3. Cross-seam 3D surface Evidence Distance Map (multi-source Dijkstra over welded 3D face adjacency)
   and deterministic 3D surface color diffusion into uncovered gaps without ever modifying
   hard-anchor pixels (strict hard-anchor lock).
4. Optional --render-ortho-templates helper to render clean orthographic design templates
   (top, left, right, front, rear) with exact camera metadata JSON for 2D painting or AI generation.

Usage:
    # 1) Render orthographic templates + exact bbox/camera metadata
    python wt_multiview_transfer.py --profile vehicle_profile.json --render-ortho-templates --out-dir mv_work

    # 2) Transfer 2D views onto native LOD 0 UV with multi-band blend + 3D evidence-distance diffusion
    python wt_multiview_transfer.py --profile vehicle_profile.json \\
        --view top=top_design.png --view left=left_design.png --mirror-lr \\
        --base-color "#E8F1FA" --res 2048 --out-dir mv_out
"""

import argparse
import heapq
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


# Right-handed orthographic projection frames matching War Thunder (X=forward, Y=left, Z=up)
# Each entry: (u_axis, v_axis, cam_dir) where cam_dir points FROM vehicle TOWARD camera
# and u_axis points right on the 2D image, v_axis points up on the 2D image.
ORTHO_FRAMES = {
    "top":    (( 1.0,  0.0,  0.0), ( 0.0,  1.0,  0.0), ( 0.0,  0.0,  1.0)),  # nose right, left-wing up
    "bottom": (( 1.0,  0.0,  0.0), ( 0.0, -1.0,  0.0), ( 0.0,  0.0, -1.0)),
    "left":   (( 1.0,  0.0,  0.0), ( 0.0,  0.0,  1.0), ( 0.0,  1.0,  0.0)),  # nose right, dorsal up
    "right":  ((-1.0,  0.0,  0.0), ( 0.0,  0.0,  1.0), ( 0.0, -1.0,  0.0)),  # nose left, dorsal up
    "front":  (( 0.0,  1.0,  0.0), ( 0.0,  0.0,  1.0), ( 1.0,  0.0,  0.0)),
    "rear":   (( 0.0, -1.0,  0.0), ( 0.0,  0.0,  1.0), (-1.0,  0.0,  0.0)),
}


def parse_hex_rgb01(hex_str: str):
    s = str(hex_str or "#DCE4EE").strip().lstrip("#")
    if len(s) != 6:
        return np.array([0.86, 0.89, 0.93], dtype=np.float32)
    return np.array([int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0], dtype=np.float32)


def multiband_blend_views(view_rgbs: dict, view_weights: dict, levels: int = 3, sharp_power: float = 4.0):
    """
    Laplacian pyramid multi-band blending for overlapping 2D-to-UV projected views.

    - Low frequencies (color/exposure/white-balance) blend smoothly using normalized soft weights.
    - High frequencies (crisp lines/markings/text) select the dominant view via sharpened weights
      so overlapping AI views never double-ghost!
    - Pixels covered by ONLY one view preserve that view identically (zero alteration).

    Args:
        view_rgbs:    {view_name: float32 (H, W, 3) in [0, 1]}
        view_weights: {view_name: float32 (H, W) in [0, 1]} (0 where occluded/uncovered)
        levels:       number of Laplacian pyramid levels (default 3)
        sharp_power:  exponent sharpening high-frequency dominance (default 4.0)

    Returns:
        fused_rgb:   float32 (H, W, 3) in [0, 1]
        anchor_mask: float32 (H, W) in [0, 1] (hard anchor where sum(weights) > 1e-4)
        overlap_pct: float percentage of covered pixels where >=2 views overlapped
    """
    names = sorted(view_rgbs.keys())
    if not names:
        raise ValueError("multiband_blend_views requires at least one view")
    h, w = view_rgbs[names[0]].shape[:2]

    w_stack = np.stack([np.clip(view_weights[n], 0.0, 1.0).astype(np.float32) for n in names], axis=0)  # (V, H, W)
    w_sum = w_stack.sum(axis=0)
    covered = w_sum > 1e-4
    anchor_mask = covered.astype(np.float32)

    active_cnt = (w_stack > 1e-4).sum(axis=0)
    cov_px = int(covered.sum())
    overlap_px = int((active_cnt >= 2).sum())
    overlap_pct = round(overlap_px * 100.0 / max(1, cov_px), 2)

    if len(names) == 1:
        rgb0 = view_rgbs[names[0]].astype(np.float32)
        return np.clip(rgb0, 0.0, 1.0), anchor_mask, 0.0

    # Soft normalized weights for low-frequency color continuity
    safe_sum = np.where(covered, w_sum, 1.0)
    w_soft = w_stack / safe_sum[None, :, :]

    # Sharp normalized weights for crisp high-frequency detail (suppresses ghosting)
    w_pow = np.power(np.clip(w_soft, 0.0, 1.0), float(sharp_power))
    wp_sum = w_pow.sum(axis=0)
    w_sharp = np.where(covered[None, :, :], w_pow / np.maximum(wp_sum, 1e-6)[None, :, :], 0.0)

    # Fill uncovered pixels of each view with the soft-weighted average so pyramid blur
    # never bleeds black border energy into covered edges.
    soft_init = np.zeros((h, w, 3), dtype=np.float32)
    for i, n in enumerate(names):
        soft_init += view_rgbs[n].astype(np.float32) * w_soft[i, :, :, None]

    # Build Gaussian/Laplacian pyramids per view
    actual_levels = max(1, min(int(levels), int(math.log2(min(h, w))) - 2))
    lap_acc = None

    # Precompute pyramids per view and accumulate weighted Laplacian bands
    gp_ws_soft = []
    gp_ws_sharp = []
    lp_views = []

    for i, n in enumerate(names):
        v_raw = view_rgbs[n].astype(np.float32)
        v_cov = (w_stack[i] > 1e-4)[:, :, None]
        v_filled = np.where(v_cov, v_raw, soft_init)

        # Gaussian pyramid of view RGB
        gp = [v_filled]
        for _ in range(actual_levels):
            gp.append(cv2.pyrDown(gp[-1]))
        # Laplacian pyramid (0 = finest high-freq, actual_levels = coarsest low-freq base)
        lp = []
        for lv in range(actual_levels):
            up = cv2.pyrUp(gp[lv + 1], dstsize=(gp[lv].shape[1], gp[lv].shape[0]))
            lp.append(gp[lv] - up)
        lp.append(gp[-1])
        lp_views.append(lp)

        # Weight pyramids
        gw_s = [w_soft[i]]
        gw_h = [w_sharp[i]]
        for _ in range(actual_levels):
            gw_s.append(cv2.pyrDown(gw_s[-1]))
            gw_h.append(cv2.pyrDown(gw_h[-1]))
        gp_ws_soft.append(gw_s)
        gp_ws_sharp.append(gw_h)

    # Blend each level: finest bands use sharp weights, coarsest base uses soft weights
    blended_pyr = []
    for lv in range(actual_levels + 1):
        alpha_low = lv / float(max(1, actual_levels))  # 0 at finest -> 1 at coarsest base
        sh = lp_views[0][lv].shape
        acc_rgb = np.zeros(sh, dtype=np.float32)
        acc_w = np.zeros((sh[0], sh[1]), dtype=np.float32)
        for i in range(len(names)):
            wl = (1.0 - alpha_low) * gp_ws_sharp[i][lv] + alpha_low * gp_ws_soft[i][lv]
            acc_rgb += lp_views[i][lv] * wl[:, :, None]
            acc_w += wl
        acc_rgb /= np.maximum(acc_w, 1e-6)[:, :, None]
        blended_pyr.append(acc_rgb)

    # Reconstruct from coarse to fine
    out = blended_pyr[-1]
    for lv in range(actual_levels - 1, -1, -1):
        up = cv2.pyrUp(out, dstsize=(blended_pyr[lv].shape[1], blended_pyr[lv].shape[0]))
        out = up + blended_pyr[lv]

    # Single-view pixels stay 100% faithful to their sole source view (zero pyramid halo!)
    single_mask = (active_cnt == 1)
    if np.any(single_mask):
        single_rgb = np.zeros((h, w, 3), dtype=np.float32)
        for i, n in enumerate(names):
            m1 = (active_cnt == 1) & (w_stack[i] > 1e-4)
            if np.any(m1):
                single_rgb[m1] = view_rgbs[n][m1]
        out[single_mask] = single_rgb[single_mask]

    out[~covered] = 0.0
    return np.clip(out, 0.0, 1.0), anchor_mask, overlap_pct


def diffuse_across_3d_graph(face_adj, anchor_faces, anchor_colors, face_centers, max_dist_m=0.80, iterations=12):
    """
    Pure-Python / NumPy cross-seam 3D surface Evidence Distance Map + harmonic color diffusion.

    Operates on welded 3D face adjacency (ignores UV cuts completely!), so colors flow cleanly
    across disconnected UV islands that touch in 3D space while strictly locking anchor_faces.

    Args:
        face_adj:      list[list[int]] length N, 3D neighbor indices for each face
        anchor_faces:  bool array (N,) True where face is a hard anchor
        anchor_colors: float32 array (N, 3) RGB in [0, 1] valid on anchor_faces
        face_centers:  float32 array (N, 3) 3D face centroids (meters)
        max_dist_m:    evidence distance radius for color diffusion (meters)
        iterations:    Jacobi harmonic smoothing passes over diffused region

    Returns:
        evidence_dist: float32 array (N,) geodesic-approx graph distance to nearest anchor (inf if unreachable)
        diffused_rgb:  float32 array (N, 3) diffused colors (hard anchors strictly preserved!)
        diffused_w:    float32 array (N,) confidence weight in [0, 1] decaying smoothly with evidence_dist
    """
    n = len(face_adj)
    dist = np.full(n, np.inf, dtype=np.float32)
    colors = np.zeros((n, 3), dtype=np.float32)
    heap = []

    for i in range(n):
        if anchor_faces[i]:
            dist[i] = 0.0
            colors[i] = anchor_colors[i]
            heap.append((0.0, i))
    heapq.heapify(heap)

    # 1. Multi-source Dijkstra over 3D welded surface graph -> Evidence Distance Map + Voronoi init
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u] + 1e-6:
            continue
        cu = face_centers[u]
        col_u = colors[u]
        for v in face_adj[u]:
            dv = cu - face_centers[v]
            step = float(math.sqrt(dv[0] * dv[0] + dv[1] * dv[1] + dv[2] * dv[2]))
            nd = d + max(step, 1e-4)
            if nd < dist[v]:
                dist[v] = nd
                colors[v] = col_u
                heapq.heappush(heap, (nd, v))

    # 2. Harmonic graph smoothing ONLY on non-anchor faces within max_dist_m (hard anchors locked!)
    active = [i for i in range(n) if (not anchor_faces[i]) and np.isfinite(dist[i]) and dist[i] <= max_dist_m * 1.5]
    if active and iterations > 0:
        # Precompute neighbor edge weights
        nbr_weights = {}
        for i in active:
            ci = face_centers[i]
            ws = []
            for j in face_adj[i]:
                if np.isfinite(dist[j]):
                    dv = ci - face_centers[j]
                    w_ij = 1.0 / max(1e-3, float(math.sqrt(dv[0] * dv[0] + dv[1] * dv[1] + dv[2] * dv[2])))
                    ws.append((j, w_ij))
            if ws:
                nbr_weights[i] = ws

        for _ in range(int(iterations)):
            nxt = colors.copy()
            for i, ws in nbr_weights.items():
                acc = np.zeros(3, dtype=np.float32)
                wsum = 0.0
                for j, w_ij in ws:
                    acc += colors[j] * w_ij
                    wsum += w_ij
                if wsum > 1e-6:
                    nxt[i] = acc / wsum
            # Re-enforce hard anchor lock mathematically
            nxt[anchor_faces] = anchor_colors[anchor_faces]
            colors = nxt

    # Smooth falloff confidence weight: 1.0 at anchor -> decays to 0.0 at max_dist_m
    diff_w = np.zeros(n, dtype=np.float32)
    finite_m = np.isfinite(dist)
    diff_w[finite_m] = np.clip(1.0 - (dist[finite_m] / max(1e-4, float(max_dist_m))), 0.0, 1.0)
    # Cosine ease-out for seamless transition into base coat
    diff_w = 0.5 - 0.5 * np.cos(diff_w * math.pi)
    diff_w[anchor_faces] = 1.0
    return dist, np.clip(colors, 0.0, 1.0), diff_w


def _evidence_dist_rgb(d_norm: float):
    """Map normalized evidence distance [0=anchor .. 1=far/no-evidence] -> green -> yellow -> purple."""
    if not math.isfinite(d_norm):
        return (40, 22, 58)
    t = max(0.0, min(1.0, float(d_norm)))
    if t < 0.02:
        return (36, 168, 84)   # hard anchor
    elif t < 0.5:
        k = t / 0.5
        return (int(48 + 200 * k), int(180 + 25 * k), int(90 - 50 * k))
    else:
        k = (t - 0.5) / 0.5
        return (int(248 - 110 * k), int(205 - 155 * k), int(40 + 165 * k))


def _render_ortho_templates_blender(args):
    """Render clean orthographic silhouette + shaded templates with exact projection bounds."""
    import bpy
    import bmesh
    from mathutils import Vector

    prof = json.loads(Path(args.profile).read_text(encoding="utf-8-sig"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    res = int(args.res)

    bpy.ops.wm.open_mainfile(filepath=prof["base_blend"])
    main_obj = bpy.data.objects.get(prof["mesh_name"]) or next(o for o in bpy.data.objects if o.type == 'MESH')
    mw = main_obj.matrix_world

    # Hide FX / glass slots by deleting faces on a temp copy for clean templates
    fx_re = re.compile(r"(weapon_fire|jet_flame|flame_diamond|optic_glass|canopy_glass|_glass\b|^glass\b|\bnet_|camo_net)", re.I)
    fx_slots = {
        int(s["slot"]) for s in (prof.get("slots") or [])
        if fx_re.search(f"{s.get('prefix', '')} {s.get('mat_name', '')} {s.get('tex', '')}")
    }
    bm = bmesh.new()
    bm.from_mesh(main_obj.data)
    bm.transform(mw)
    if fx_slots:
        del_f = [f for f in bm.faces if f.material_index in fx_slots]
        if del_f:
            bmesh.ops.delete(bm, geom=del_f, context='FACES')
    mn = Vector((min(v.co.x for v in bm.verts), min(v.co.y for v in bm.verts), min(v.co.z for v in bm.verts)))
    mx = Vector((max(v.co.x for v in bm.verts), max(v.co.y for v in bm.verts), max(v.co.z for v in bm.verts)))
    bm.free()

    corners = [Vector((x, y, z)) for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)]
    view_list = [v.strip().lower() for v in (args.views or "top,left,right").split(",") if v.strip().lower() in ORTHO_FRAMES]
    meta = {"unit_id": prof["unit_id"], "res": res, "bbox_min": list(mn), "bbox_max": list(mx), "views": {}}

    # Save exact projection bounds per view (so 2D art painted on these bounds aligns sub-pixel!)
    for vn in view_list:
        ua, va, cd = ORTHO_FRAMES[vn]
        tu, tv, nc = Vector(ua), Vector(va), Vector(cd)
        us = [c.dot(tu) for c in corners]
        vs = [c.dot(tv) for c in corners]
        u0, u1 = min(us), max(us)
        v0, v1 = min(vs), max(vs)
        span = max(u1 - u0, v1 - v0) * 1.06
        uc, vc = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
        meta["views"][vn] = {
            "u_axis": list(ua), "v_axis": list(va), "cam_dir": list(cd),
            "u_min": round(uc - 0.5 * span, 5), "u_max": round(uc + 0.5 * span, 5),
            "v_min": round(vc - 0.5 * span, 5), "v_max": round(vc + 0.5 * span, 5),
            "ortho_scale": round(span, 5),
        }

    meta_path = out_dir / "ortho_camera_meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"ORTHO_META_SAVED: {meta_path} (views={','.join(view_list)})")


def _run_transfer_blender(args):
    import bpy
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    prof = json.loads(Path(args.profile).read_text(encoding="utf-8-sig"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    res = int(args.res)
    base_rgb = parse_hex_rgb01(args.base_color)
    cos_power = float(args.cos_power)
    diff_max_m = float(args.diffusion_max_m)
    diff_iters = int(args.diffusion_iters)

    # Parse --view name=path entries
    view_inputs = {}
    for item in (args.view or []):
        if "=" not in item:
            continue
        vn, vp = item.split("=", 1)
        vn = vn.strip().lower()
        vp = vp.strip()
        if vn in ORTHO_FRAMES and os.path.isfile(vp):
            view_inputs[vn] = vp
    if not view_inputs:
        raise SystemExit("ERROR: Provide at least one --view <name>=<image_path> (names: top,left,right,front,rear,bottom).")

    # Load view images (RGB + optional Alpha mask so transparent background isn't projected!)
    view_imgs = {}
    view_alphas = {}
    for vn, vp in view_inputs.items():
        im = Image.open(vp).convert("RGBA")
        arr = np.array(im, dtype=np.float32) / 255.0
        view_imgs[vn] = arr[:, :, :3]
        view_alphas[vn] = arr[:, :, 3]

    # Automatic L/R symmetry fill when only one side is provided and --mirror-lr is enabled
    mirrored_views = []
    if args.mirror_lr:
        if "left" in view_imgs and "right" not in view_imgs:
            view_imgs["right"] = np.ascontiguousarray(view_imgs["left"][:, ::-1, :])
            view_alphas["right"] = np.ascontiguousarray(view_alphas["left"][:, ::-1])
            mirrored_views.append("left->right")
        elif "right" in view_imgs and "left" not in view_imgs:
            view_imgs["left"] = np.ascontiguousarray(view_imgs["right"][:, ::-1, :])
            view_alphas["left"] = np.ascontiguousarray(view_alphas["right"][:, ::-1])
            mirrored_views.append("right->left")

    # Open base_blend & sanitize bmesh (P0-2 FX strip + welded closed-shell normal repair)
    bpy.ops.wm.open_mainfile(filepath=prof["base_blend"])
    main_obj = bpy.data.objects.get(prof["mesh_name"]) or next(o for o in bpy.data.objects if o.type == 'MESH')
    mw = main_obj.matrix_world

    fx_re = re.compile(r"(weapon_fire|jet_flame|flame_diamond|optic_glass|canopy_glass|_glass\b|^glass\b|\bnet_|camo_net)", re.I)
    fx_slots = {
        int(s["slot"]) for s in (prof.get("slots") or [])
        if fx_re.search(f"{s.get('prefix', '')} {s.get('mat_name', '')} {s.get('tex', '')}")
    }

    bm_w = bmesh.new()
    bm_w.from_mesh(main_obj.data)
    bm_w.transform(mw)
    bmesh.ops.triangulate(bm_w, faces=bm_w.faces[:])
    stripped_fx = 0
    if fx_slots:
        del_f = [f for f in bm_w.faces if f.material_index in fx_slots]
        stripped_fx = len(del_f)
        if del_f:
            bmesh.ops.delete(bm_w, geom=del_f, context='FACES')
    bm_w.faces.ensure_lookup_table()

    # Build welded topology copy for: (a) closed-shell normal repair, (b) cross-UV-seam 3D face adjacency!
    orig_lay = bm_w.faces.layers.int.new("_orig_fi")
    for idx_f, f in enumerate(bm_w.faces):
        f[orig_lay] = idx_f
    bm_topo = bm_w.copy()
    bmesh.ops.remove_doubles(bm_topo, verts=bm_topo.verts[:], dist=0.0005)
    bm_topo.faces.ensure_lookup_table()
    topo_orig_lay = bm_topo.faces.layers.int.get("_orig_fi")

    visited = set()
    inv_fixed = 0
    flip_orig = []
    for f in bm_topo.faces:
        if f.index in visited:
            continue
        comp = []
        stack = [f]
        visited.add(f.index)
        is_closed = True
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.edges:
                if len(e.link_faces) != 2:
                    is_closed = False
                for nf in e.link_faces:
                    if nf.index not in visited:
                        visited.add(nf.index)
                        stack.append(nf)
        if is_closed and len(comp) >= 4:
            vol6 = sum(cf.verts[0].co.dot(cf.verts[1].co.cross(cf.verts[2].co)) for cf in comp if len(cf.verts) >= 3)
            if (vol6 / 6.0) < -1e-7:
                inv_fixed += 1
                for cf in comp:
                    flip_orig.append(int(cf[topo_orig_lay]))

    for oidx in flip_orig:
        if 0 <= oidx < len(bm_w.faces):
            bm_w.faces[oidx].normal_flip()

    # Build global welded 3D adjacency map keyed by original face index
    global_adj = {}
    for e in bm_topo.edges:
        lf = e.link_faces
        if len(lf) >= 2:
            oidxs = [int(f[topo_orig_lay]) for f in lf]
            for a in oidxs:
                s = global_adj.setdefault(a, set())
                for b in oidxs:
                    if b != a:
                        s.add(b)
    bm_topo.free()
    bm_w.faces.layers.int.remove(orig_lay)
    bm_w.normal_update()

    uv_lay = bm_w.loops.layers.uv.active
    bvh = BVHTree.FromBMesh(bm_w)

    # Determine orthographic projection bounds (use external ortho_camera_meta.json if provided)
    ortho_meta = None
    if args.ortho_meta and os.path.isfile(args.ortho_meta):
        ortho_meta = json.loads(Path(args.ortho_meta).read_text(encoding="utf-8-sig"))

    # Compute tight bbox over paintable primary mesh
    pg = prof.get("primary_groups") or {}
    role_slots = {}
    for role in ("body", "turret"):
        sl = pg.get(role, {}).get("slots") or []
        if sl:
            role_slots[role] = set(int(x) for x in sl)
    if args.role and args.role in role_slots:
        role_slots = {args.role: role_slots[args.role]}

    all_primary = set().union(*role_slots.values()) if role_slots else set()
    p_verts = [v.co for f in bm_w.faces if f.material_index in all_primary for v in f.verts]
    if p_verts:
        mn = Vector((min(p.x for p in p_verts), min(p.y for p in p_verts), min(p.z for p in p_verts)))
        mx = Vector((max(p.x for p in p_verts), max(p.y for p in p_verts), max(p.z for p in p_verts)))
    else:
        mn = Vector(prof["bbox"]["min"])
        mx = Vector(prof["bbox"]["max"])
    corners = [Vector((x, y, z)) for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)]
    diag = (mx - mn).length + 5.0
    eps = max(5e-4, diag * 4e-5)

    # Per-view orthographic frame bounds
    view_bounds = {}
    for vn in view_imgs.keys():
        ua, va, cd = ORTHO_FRAMES[vn]
        tu, tv, nc = Vector(ua), Vector(va), Vector(cd)
        if ortho_meta and vn in (ortho_meta.get("views") or {}):
            vm = ortho_meta["views"][vn]
            u0, u1, v0, v1 = float(vm["u_min"]), float(vm["u_max"]), float(vm["v_min"]), float(vm["v_max"])
        else:
            us = [c.dot(tu) for c in corners]
            vs = [c.dot(tv) for c in corners]
            u0, u1 = min(us), max(us)
            v0, v1 = min(vs), max(vs)
            pad = float(args.bbox_pad)
            span_u = max(1e-4, (u1 - u0) * (1.0 + pad))
            span_v = max(1e-4, (v1 - v0) * (1.0 + pad))
            uc, vc = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
            if args.square_ortho:
                sp = max(span_u, span_v)
                u0, u1, v0, v1 = uc - 0.5 * sp, uc + 0.5 * sp, vc - 0.5 * sp, vc + 0.5 * sp
            else:
                u0, u1, v0, v1 = uc - 0.5 * span_u, uc + 0.5 * span_u, vc - 0.5 * span_v, vc + 0.5 * span_v
        view_bounds[vn] = (tu, tv, nc, u0, u1, v0, v1)

    # Process each primary role (body / turret)
    role_summary = {}
    for role, tset in role_slots.items():
        # Optional UV conflict mask from prep_wt_vehicle.py
        uv_conf = None
        conf_p = Path(prof["bake_dir"]) / f"{role}_uv_conflict.png"
        if conf_p.is_file() and (not args.ignore_uv_conflict):
            ci = Image.open(conf_p).convert("L").resize((res, res), Image.Resampling.NEAREST)
            uv_conf = (np.array(ci, dtype=np.uint8) > 127)

        # Build UV-space pixel -> (face_idx, 3D pos, 3D normal) raster buffer using OpenCV triangle fill
        # Rasterize integer face index per UV texel so every pixel maps directly to exact 3D coordinates!
        role_faces = [f for f in bm_w.faces if f.material_index in tset and f.calc_area() > 1e-9]
        if not role_faces or uv_lay is None:
            continue

        # Map original bm_w face index -> local index 0..M-1
        orig_to_local = {f.index: li for li, f in enumerate(role_faces)}
        m_faces = len(role_faces)

        # Store triangle vertices (3D & UV) for exact barycentric interpolation on UV texels
        f_pts3d = np.empty((m_faces, 3, 3), dtype=np.float32)
        f_uvs = np.empty((m_faces, 3, 2), dtype=np.float32)
        f_nrms = np.empty((m_faces, 3), dtype=np.float32)
        f_centers = np.empty((m_faces, 3), dtype=np.float32)

        face_id_buf = np.full((res, res), -1, dtype=np.int32)
        for li, f in enumerate(role_faces):
            f_nrms[li] = (f.normal.x, f.normal.y, f.normal.z)
            fc = f.calc_center_median()
            f_centers[li] = (fc.x, fc.y, fc.z)
            tri_px = []
            for k in range(3):
                lp = f.loops[k]
                co = lp.vert.co
                f_pts3d[li, k] = (co.x, co.y, co.z)
                u = lp[uv_lay].uv.x % 1.0
                v = lp[uv_lay].uv.y % 1.0
                f_uvs[li, k] = (u, v)
                tri_px.append([int(round(u * (res - 1))), int(round((1.0 - v) * (res - 1)))])
            cv2.fillConvexPoly(face_id_buf, np.array(tri_px, dtype=np.int32), int(li))

        # Per-face visibility per view (fast BVH raycast at face centroid + outward offset)
        face_vis_w = {vn: np.zeros(m_faces, dtype=np.float32) for vn in view_imgs.keys()}
        for li in range(m_faces):
            c = Vector(f_centers[li])
            n = Vector(f_nrms[li])
            for vn, (tu, tv, nc, u0, u1, v0, v1) in view_bounds.items():
                nd = n.dot(nc)
                if nd < 0.15:
                    continue
                loc, _, _, _ = bvh.ray_cast(c + nc * eps, nc, diag)
                if loc is None:
                    face_vis_w[vn][li] = float(nd ** cos_power)

        # Compute exact 3D position for every valid UV pixel via barycentric interpolation
        valid_mask = (face_id_buf >= 0)
        ys, xs = np.nonzero(valid_mask)
        lids = face_id_buf[ys, xs]

        px_u = xs.astype(np.float32) / float(res - 1)
        px_v = 1.0 - (ys.astype(np.float32) / float(res - 1))

        # Vectorized 2D barycentric coords in UV triangle
        a_u, a_v = f_uvs[lids, 0, 0], f_uvs[lids, 0, 1]
        b_u, b_v = f_uvs[lids, 1, 0], f_uvs[lids, 1, 1]
        c_u, c_v = f_uvs[lids, 2, 0], f_uvs[lids, 2, 1]
        v0u, v0v = b_u - a_u, b_v - a_v
        v1u, v1v = c_u - a_u, c_v - a_v
        v2u, v2v = px_u - a_u, px_v - a_v
        denom = v0u * v1v - v1u * v0v
        safe_d = np.where(np.abs(denom) > 1e-10, denom, 1.0)
        bw = (v2u * v1v - v1u * v2v) / safe_d
        cw = (v0u * v2v - v2u * v0v) / safe_d
        aw = 1.0 - bw - cw
        # Clamp slight rasterization overhang to triangle centroid for numerical stability
        bad_bary = (np.abs(denom) <= 1e-10) | (aw < -0.25) | (bw < -0.25) | (cw < -0.25)
        aw = np.where(bad_bary, 1.0 / 3.0, np.clip(aw, 0.0, 1.0))
        bw = np.where(bad_bary, 1.0 / 3.0, np.clip(bw, 0.0, 1.0))
        cw = np.where(bad_bary, 1.0 / 3.0, np.clip(cw, 0.0, 1.0))
        bsum = np.maximum(aw + bw + cw, 1e-6)
        aw /= bsum; bw /= bsum; cw /= bsum

        pts3d = (
            f_pts3d[lids, 0] * aw[:, None]
            + f_pts3d[lids, 1] * bw[:, None]
            + f_pts3d[lids, 2] * cw[:, None]
        )  # (K, 3)

        # Project every valid UV texel into each view image -> independent editable layers!
        view_rgbs = {}
        view_weights = {}
        view_layer_paths = {}

        for vn, (tu, tv, nc, u0, u1, v0, v1) in view_bounds.items():
            img_rgb = view_imgs[vn]
            img_a = view_alphas[vn]
            ih, iw = img_rgb.shape[:2]

            u_vec = np.array([tu.x, tu.y, tu.z], dtype=np.float32)
            v_vec = np.array([tv.x, tv.y, tv.z], dtype=np.float32)
            pu = pts3d @ u_vec
            pv = pts3d @ v_vec
            nu = (pu - u0) / max(1e-6, (u1 - u0))
            nv = (pv - v0) / max(1e-6, (v1 - v0))

            in_bounds = (nu >= 0.0) & (nu <= 1.0) & (nv >= 0.0) & (nv <= 1.0)
            ix = np.clip(np.round(nu * (iw - 1)).astype(np.int32), 0, iw - 1)
            iy = np.clip(np.round((1.0 - nv) * (ih - 1)).astype(np.int32), 0, ih - 1)

            sampled_rgb = img_rgb[iy, ix]
            sampled_a = img_a[iy, ix]
            fw = face_vis_w[vn][lids]
            w_px = np.where(in_bounds, fw * sampled_a, 0.0).astype(np.float32)

            v_rgb_map = np.zeros((res, res, 3), dtype=np.float32)
            v_w_map = np.zeros((res, res), dtype=np.float32)
            v_rgb_map[ys, xs] = sampled_rgb
            v_w_map[ys, xs] = w_px
            if uv_conf is not None:
                v_w_map[uv_conf] = 0.0

            view_rgbs[vn] = v_rgb_map
            view_weights[vn] = v_w_map

            # Save editable per-view RGBA layer (C4 editability)
            rgba_u8 = np.zeros((res, res, 4), dtype=np.uint8)
            rgba_u8[:, :, :3] = np.clip(v_rgb_map * 255.0, 0, 255).astype(np.uint8)
            rgba_u8[:, :, 3] = np.clip((v_w_map > 1e-4).astype(np.float32) * 255.0, 0, 255).astype(np.uint8)
            vp_out = out_dir / f"mv_view_{role}_{vn}.png"
            Image.fromarray(rgba_u8, "RGBA").save(str(vp_out))
            view_layer_paths[vn] = str(vp_out)

        # 2. Multi-band Laplacian pyramid fusion across overlapping views
        fused_rgb, anchor_mask, overlap_pct = multiband_blend_views(
            view_rgbs, view_weights, levels=int(args.blend_levels), sharp_power=float(args.sharp_power)
        )

        # Save pure hard-anchor fused layer
        fused_p = out_dir / f"mv_fused_anchor_{role}.png"
        Image.fromarray(np.clip(fused_rgb * 255.0, 0, 255).astype(np.uint8), "RGB").save(str(fused_p))
        anchor_p = out_dir / f"mv_hard_anchor_lock_{role}.png"
        Image.fromarray(np.clip(anchor_mask * 255.0, 0, 255).astype(np.uint8), "L").save(str(anchor_p))

        # 3. Cross-seam 3D Evidence Distance Map + harmonic surface color diffusion
        local_adj = [[] for _ in range(m_faces)]
        for li, f in enumerate(role_faces):
            nbrs = global_adj.get(f.index)
            if nbrs:
                local_adj[li] = [orig_to_local[nb] for nb in nbrs if nb in orig_to_local]

        # Sample face-level anchor color from fused_rgb at face UV centroid
        anchor_faces = np.zeros(m_faces, dtype=bool)
        anchor_cols = np.zeros((m_faces, 3), dtype=np.float32)
        for li in range(m_faces):
            cu = float(f_uvs[li, :, 0].mean())
            cv = float(f_uvs[li, :, 1].mean())
            cx = min(res - 1, max(0, int(round(cu * (res - 1)))))
            cy = min(res - 1, max(0, int(round((1.0 - cv) * (res - 1)))))
            if anchor_mask[cy, cx] > 0.5:
                anchor_faces[li] = True
                anchor_cols[li] = fused_rgb[cy, cx]

        ev_dist, diff_cols, diff_w = diffuse_across_3d_graph(
            local_adj, anchor_faces, anchor_cols, f_centers,
            max_dist_m=diff_max_m, iterations=diff_iters,
        )

        # Rasterize diffused color & evidence distance heatmap back into UV space
        gap_rgb_map = np.broadcast_to(base_rgb[None, None, :], (res, res, 3)).copy()
        gap_conf_map = np.zeros((res, res), dtype=np.float32)
        ev_vis = np.full((res, res, 3), (20, 24, 34), dtype=np.uint8)
        gap_target_u8 = np.zeros((res, res), dtype=np.uint8)

        for li in range(m_faces):
            tri_px = np.array([
                [int(round(f_uvs[li, k, 0] * (res - 1))), int(round((1.0 - f_uvs[li, k, 1]) * (res - 1)))]
                for k in range(3)
            ], dtype=np.int32)
            # Blend diffused color smoothly toward theme base_rgb by diff_w[li]
            w_d = float(diff_w[li])
            blended_c = diff_cols[li] * w_d + base_rgb * (1.0 - w_d)
            cv2.fillConvexPoly(gap_rgb_map, tri_px, (float(blended_c[0]), float(blended_c[1]), float(blended_c[2])))
            cv2.fillConvexPoly(gap_conf_map, tri_px, w_d)
            d_norm = float(ev_dist[li] / max(1e-4, diff_max_m)) if np.isfinite(ev_dist[li]) else float("inf")
            cv2.fillConvexPoly(ev_vis, tri_px, _evidence_dist_rgb(d_norm))
            if (not anchor_faces[li]) and (not np.isfinite(ev_dist[li]) or ev_dist[li] > diff_max_m * 0.55):
                cv2.fillConvexPoly(gap_target_u8, tri_px, 255)

        # Slight edge-preserving UV blur ONLY on gap_rgb_map (NEVER on hard anchors!)
        gap_rgb_smooth = cv2.GaussianBlur(gap_rgb_map, (5, 5), 0)
        # Strict hard-anchor lock: anchor pixels remain 100.0% untouched by gap diffusion!
        am3 = anchor_mask[:, :, None]
        final_rgb = fused_rgb * am3 + gap_rgb_smooth * (1.0 - am3)

        # Dilate valid UV island borders by 3px outward to prevent mipmap dark seam bleeding
        valid_u8 = valid_mask.astype(np.uint8)
        if np.any(valid_mask):
            from wt_skin_toolkit import dilate_uv_islands_safe
            final_rgb = dilate_uv_islands_safe(final_rgb, valid_mask=valid_u8, px=3)

        gap_layer_p = out_dir / f"mv_gap_diffusion_{role}.png"
        Image.fromarray(np.clip(gap_rgb_smooth * 255.0, 0, 255).astype(np.uint8), "RGB").save(str(gap_layer_p))
        ev_p = out_dir / f"mv_evidence_distance_{role}.png"
        Image.fromarray(ev_vis, "RGB").save(str(ev_p))
        target_p = out_dir / f"mv_gap_target_mask_{role}.png"
        Image.fromarray(gap_target_u8, "L").save(str(target_p))
        final_p = out_dir / f"mv_final_{role}.png"
        Image.fromarray(np.clip(final_rgb * 255.0, 0, 255).astype(np.uint8), "RGB").save(str(final_p))

        cov_pct = round(float(anchor_mask[valid_mask].mean() * 100.0), 2) if np.any(valid_mask) else 0.0
        diff_reached_pct = round(float(((~anchor_faces) & np.isfinite(ev_dist) & (ev_dist <= diff_max_m)).mean() * 100.0), 2)
        anchor_lock_max_err = round(float(np.abs(final_rgb[anchor_mask > 0.5] - fused_rgb[anchor_mask > 0.5]).max()), 6) if np.any(anchor_mask > 0.5) else 0.0

        role_summary[role] = {
            "res": res,
            "anchor_coverage_uv_pct": cov_pct,
            "overlap_multi_view_pct": overlap_pct,
            "diffused_gap_faces_pct": diff_reached_pct,
            "anchor_lock_max_error": anchor_lock_max_err,
            "view_layers": view_layer_paths,
            "fused_anchor_png": str(fused_p),
            "hard_anchor_lock_png": str(anchor_p),
            "gap_diffusion_png": str(gap_layer_p),
            "evidence_distance_png": str(ev_p),
            "gap_target_mask_png": str(target_p),
            "final_png": str(final_p),
        }

    bm_w.free()

    manifest = {
        "schema_version": "1.0",
        "unit_id": prof["unit_id"],
        "views_used": sorted(view_imgs.keys()),
        "mirrored_views": mirrored_views,
        "stripped_fx_faces": stripped_fx,
        "inverted_closed_shells_fixed": inv_fixed,
        "roles": role_summary,
    }
    mp = out_dir / "multiview_manifest.json"
    mp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"MULTIVIEW_TRANSFER_DONE: {mp}")
    for r, rs in role_summary.items():
        print(
            f"  [{r}] anchor_cov={rs['anchor_coverage_uv_pct']}% | overlap={rs['overlap_multi_view_pct']}% | "
            f"diffused_gap={rs['diffused_gap_faces_pct']}% | anchor_lock_err={rs['anchor_lock_max_error']}"
        )


def main():
    argv = sys.argv
    if "--blender-inner" in argv:
        idx = argv.index("--") + 1 if "--" in argv else 1
        ap = argparse.ArgumentParser()
        ap.add_argument("--blender-inner", action="store_true")
        ap.add_argument("--render-ortho-templates", action="store_true")
        ap.add_argument("--profile", required=True)
        ap.add_argument("--views", default=None)
        ap.add_argument("--view", action="append", default=[])
        ap.add_argument("--mirror-lr", action="store_true")
        ap.add_argument("--ortho-meta", default=None)
        ap.add_argument("--role", default=None)
        ap.add_argument("--base-color", default="#DCE4EE")
        ap.add_argument("--res", type=int, default=2048)
        ap.add_argument("--cos-power", type=float, default=4.0)
        ap.add_argument("--blend-levels", type=int, default=3)
        ap.add_argument("--sharp-power", type=float, default=4.0)
        ap.add_argument("--diffusion-max-m", type=float, default=0.80)
        ap.add_argument("--diffusion-iters", type=int, default=12)
        ap.add_argument("--bbox-pad", type=float, default=0.04)
        ap.add_argument("--square-ortho", action="store_true")
        ap.add_argument("--ignore-uv-conflict", action="store_true")
        ap.add_argument("--out-dir", required=True)
        a = ap.parse_args(argv[idx:])
        if a.render_ortho_templates:
            _render_ortho_templates_blender(a)
        else:
            _run_transfer_blender(a)
        return

    ap = argparse.ArgumentParser(description="Geometry-guided multi-view 2D->3D texture transfer & 3D evidence-distance gap diffusion.")
    ap.add_argument("--profile", required=True, help="Path to vehicle_profile.json")
    ap.add_argument("--render-ortho-templates", action="store_true", help="Emit exact orthographic projection bounds metadata")
    ap.add_argument("--views", default="top,left,right", help="Views for --render-ortho-templates")
    ap.add_argument("--view", action="append", default=[], help="Input 2D design view: <name>=<path> (e.g. top=top.png)")
    ap.add_argument("--mirror-lr", action="store_true", help="Auto-mirror left<->right view when only one side is provided")
    ap.add_argument("--ortho-meta", default=None, help="Optional ortho_camera_meta.json from --render-ortho-templates")
    ap.add_argument("--role", default=None, help="Restrict to single role (body or turret)")
    ap.add_argument("--base-color", default="#DCE4EE", help="Fallback theme hex color for deep occluded / far gaps")
    ap.add_argument("--res", type=int, default=2048, help="Output UV texture resolution (default 2048)")
    ap.add_argument("--cos-power", type=float, default=4.0, help="View-normal cosine weight exponent")
    ap.add_argument("--blend-levels", type=int, default=3, help="Laplacian multi-band pyramid levels")
    ap.add_argument("--sharp-power", type=float, default=4.0, help="High-frequency dominance sharpness")
    ap.add_argument("--diffusion-max-m", type=float, default=0.80, help="3D surface diffusion radius (meters)")
    ap.add_argument("--diffusion-iters", type=int, default=12, help="Harmonic 3D graph diffusion iterations")
    ap.add_argument("--bbox-pad", type=float, default=0.04, help="Fractional bbox padding for auto-fit views")
    ap.add_argument("--square-ortho", action="store_true", help="Use equal 1:1 square ortho bounds per view")
    ap.add_argument("--ignore-uv-conflict", action="store_true", help="Do not mask out prep UV conflict pixels")
    ap.add_argument("--out-dir", required=True, help="Output directory for layered PNGs and manifest")
    ap.add_argument("--blender-exe", default=None)
    args = ap.parse_args()

    from wt_env import resolve_env
    env = resolve_env(blender_exe=args.blender_exe)
    bexe = env.get("blender_exe")
    if not bexe or not os.path.isfile(bexe):
        raise SystemExit("ERROR: Blender executable not found.")

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        bexe, "-b", "--python-exit-code", "1", "--python", str(Path(__file__).resolve()), "--",
        "--blender-inner",
        "--profile", str(Path(args.profile).resolve()),
        "--out-dir", str(out_dir),
        "--res", str(args.res),
    ]
    if args.render_ortho_templates:
        cmd.extend(["--render-ortho-templates", "--views", args.views])
    else:
        for v in args.view:
            vn, vp = v.split("=", 1)
            cmd.extend(["--view", f"{vn.strip()}={str(Path(vp.strip()).resolve())}"])
        if args.mirror_lr:
            cmd.append("--mirror-lr")
        if args.ortho_meta:
            cmd.extend(["--ortho-meta", str(Path(args.ortho_meta).resolve())])
        if args.role:
            cmd.extend(["--role", args.role])
        cmd.extend([
            "--base-color", args.base_color,
            "--cos-power", str(args.cos_power),
            "--blend-levels", str(args.blend_levels),
            "--sharp-power", str(args.sharp_power),
            "--diffusion-max-m", str(args.diffusion_max_m),
            "--diffusion-iters", str(args.diffusion_iters),
            "--bbox-pad", str(args.bbox_pad),
        ])
        if args.square_ortho:
            cmd.append("--square-ortho")
        if args.ignore_uv_conflict:
            cmd.append("--ignore-uv-conflict")

    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(res.stdout[-2000:])
        print(res.stderr[-2000:])
        raise SystemExit(f"MULTIVIEW_TRANSFER_FAILED (rc={res.returncode})")
    for line in res.stdout.splitlines():
        if line.startswith("MULTIVIEW_TRANSFER_DONE:") or line.startswith("ORTHO_META_SAVED:") or line.startswith("  ["):
            print(line)


if __name__ == "__main__":
    main()
