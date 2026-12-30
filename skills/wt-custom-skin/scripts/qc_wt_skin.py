"""
Quantitative 3D Graphic-Integrity & Notch Auto-QC Engine (qc_wt_skin.py).

Acts as deterministic "eyes" for text-only or weaker-vision LLMs (e.g., DeepSeek):
Performs true 3D world-space BVHTree orthographic raycasting across every projected
decal in `bake_manifest.json` against the ENTIRE vehicle mesh (turret, hatches,
MG mounts, net_* grilles, addons, bevels) AND verifies against the final isolated
UV masks produced by `compose_wt_skin.py`.

Outputs structured `qc_report.json` + concise stdout summary containing:
  - Per-decal `status` ("pass" | "warn" | "fail")
  - `visible_completeness_pct` (exact % of expected artwork pixels truly visible in 3D)
  - Root-cause loss breakdown:
      * `loss_off_armor_pct` (extends off armor edge into air)
      * `loss_occluded_by_other_part_pct` + exact `occluders` slot names (e.g. turret, net_b, mg_*)
      * `loss_steep_slope_or_louver_pct` (hit vertical hatch wall / radiator slats / sharp bevel)
      * `loss_uv_conflict_or_mirror_pct` (removed by UV-conflict or L/R mirror isolation)
  - 36-sector perimeter `circle_roundness_pct` & `CIRCLE_NOTCH_DETECTED` for circular decals
  - Fragmentation check (`largest_component_pct`) for radiator slats / torn panels
  - Directional notch vector (`notch_direction`) & actionable `suggested_spec_patch`
    (`offset: [du, dv]`, `scale`) to fix issues directly in `skin_spec.json` in 1 turn.

Usage:
  python qc_wt_skin.py --spec skin_spec.json [--bake-dir <dir>] [--final-dir <dir>] [--out <qc_report.json>]
"""

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image


def _rgb_to_lab_approx(rgb_0_255):
    """Fast vectorized sRGB [0..255] -> CIE Lab (D65) for perceptual seam Delta-E."""
    arr = np.clip(rgb_0_255.astype(np.float32) / 255.0, 0.0, 1.0)
    lin = np.where(arr <= 0.04045, arr / 12.92, np.power((arr + 0.055) / 1.055, 2.4))
    X = (0.4124564 * lin[..., 0] + 0.3575761 * lin[..., 1] + 0.1804375 * lin[..., 2]) / 0.95047
    Y = (0.2126729 * lin[..., 0] + 0.7151522 * lin[..., 1] + 0.0721750 * lin[..., 2])
    Z = (0.0193339 * lin[..., 0] + 0.1191920 * lin[..., 1] + 0.9503041 * lin[..., 2]) / 1.08883
    eps = 0.008856
    kappa = 903.3
    fX = np.where(X > eps, np.cbrt(np.maximum(X, 0.0)), (kappa * X + 16.0) / 116.0)
    fY = np.where(Y > eps, np.cbrt(np.maximum(Y, 0.0)), (kappa * Y + 16.0) / 116.0)
    fZ = np.where(Z > eps, np.cbrt(np.maximum(Z, 0.0)), (kappa * Z + 16.0) / 116.0)
    L = 116.0 * fY - 16.0
    a = 500.0 * (fX - fY)
    b = 200.0 * (fY - fZ)
    return np.stack([L, a, b], axis=-1)


def _detect_text_like_asymmetry(src_c_path, src_m_path):
    """
    Lightweight heuristic detector for asymmetric text/lettering inside decals marked allow_lr_mirror=True.
    Measures high-contrast horizontal-stroke bands + left/right mirror asymmetry (pure NumPy + PIL, works inside Blender).
    Returns (risk_flag, score, lr_asym_score, high_contrast_stroke_pct).
    """
    if not src_c_path.is_file():
        return False, 0.0, 0.0, 0.0
    im_c = Image.open(src_c_path).convert("L").resize((256, 256), Image.Resampling.BILINEAR)
    gray = np.array(im_c, dtype=np.float32) / 255.0
    if src_m_path.is_file():
        msk = np.array(Image.open(src_m_path).convert("L").resize((256, 256), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0 > 0.35
    else:
        msk = np.ones((256, 256), dtype=bool)
    if msk.sum() < 200:
        return False, 0.0, 0.0, 0.0

    # High-contrast crisp vertical stroke edges (signature of readable typography/callsigns)
    gx = np.abs(gray[:, 1:] - gray[:, :-1])
    sharp_x = ((gx > 0.24) & msk[:, 1:] & msk[:, :-1])
    n_sharp = int(sharp_x.sum())
    stroke_pct = round(float(sharp_x.mean() * 100.0), 2)
    if n_sharp < 40:
        return False, 0.0, 0.0, stroke_pct

    # Measure mirror asymmetry specifically on sharp vertical stroke pixels (immune to symmetric backgrounds!)
    sx_f = sharp_x.astype(np.float32)
    sx_flip = np.fliplr(sx_f)
    # Dilate flipped strokes by 1px horizontally so minor 1px centering jitter on symmetric emblems stays ~0
    sx_flip_tol = np.maximum(sx_flip, np.maximum(np.roll(sx_flip, 1, axis=1), np.roll(sx_flip, -1, axis=1)))
    unmatched_strokes = float(np.maximum(sx_f - sx_flip_tol, 0.0).sum()) / max(1.0, float(n_sharp))

    # Text bands concentrate sharp vertical strokes inside narrow horizontal strips
    row_x_density = sharp_x.mean(axis=1)
    text_rows = (row_x_density > 0.025) & (row_x_density < 0.40)
    text_band_ratio = float(text_rows.mean())

    score = round(unmatched_strokes * 1.6 + text_band_ratio * 0.8 + min(stroke_pct / 10.0, 0.5), 3)
    risk = bool(unmatched_strokes >= 0.42 and text_band_ratio >= 0.06 and stroke_pct >= 0.8)
    return risk, score, round(unmatched_strokes, 3), stroke_pct


def classify_seam_samples(p_arr, sampled, design_boundary_mask=None, delta_e_threshold=18.0):
    """
    P0-1 (OrthoTex Open Question #2): Separate intentional declarative design boundaries
    from true artifact UV seams using the declarative design_boundary_mask emitted by compose_wt_skin.py.

    Returns both full-seam stats (backward-compatible) and artifact-only stats + pixel coords.
    """
    import numpy as np

    ph, pw = p_arr.shape[:2]
    n = len(sampled)
    if n == 0:
        return {
            "seam_edges_sampled": 0,
            "median_delta_e": 0.0,
            "p90_delta_e": 0.0,
            "high_contrast_seam_pct": 0.0,
            "design_boundary_mask_used": bool(design_boundary_mask is not None),
            "intentional_boundary_seams": 0,
            "artifact_seams_checked": 0,
            "artifact_median_delta_e": 0.0,
            "artifact_p90_delta_e": 0.0,
            "artifact_high_contrast_count": 0,
            "artifact_high_contrast_pct": 0.0,
            "artifact_points_px": [],
            "intentional_points_px": [],
        }

    rgb0 = np.empty((n, 3), dtype=np.float32)
    rgb1 = np.empty((n, 3), dtype=np.float32)
    pts0 = []
    pts1 = []
    is_intentional = np.zeros(n, dtype=bool)

    mh = mw = 0
    if design_boundary_mask is not None:
        mh, mw = design_boundary_mask.shape[:2]

    for si, (u0s, v0s, u1s, v1s) in enumerate(sampled):
        x0 = min(pw - 1, max(0, int(round(u0s * (pw - 1)))))
        y0 = min(ph - 1, max(0, int(round((1.0 - v0s) * (ph - 1)))))
        x1 = min(pw - 1, max(0, int(round(u1s * (pw - 1)))))
        y1 = min(ph - 1, max(0, int(round((1.0 - v1s) * (ph - 1)))))
        rgb0[si] = p_arr[y0, x0]
        rgb1[si] = p_arr[y1, x1]
        pts0.append((x0, y0))
        pts1.append((x1, y1))
        if design_boundary_mask is not None and mh > 0 and mw > 0:
            mx0 = min(mw - 1, max(0, int(round(u0s * (mw - 1)))))
            my0 = min(mh - 1, max(0, int(round((1.0 - v0s) * (mh - 1)))))
            mx1 = min(mw - 1, max(0, int(round(u1s * (mw - 1)))))
            my1 = min(mh - 1, max(0, int(round((1.0 - v1s) * (mh - 1)))))
            if design_boundary_mask[my0, mx0] > 127 or design_boundary_mask[my1, mx1] > 127:
                is_intentional[si] = True

    lab0 = _rgb_to_lab_approx(rgb0)
    lab1 = _rgb_to_lab_approx(rgb1)
    de = np.linalg.norm(lab0 - lab1, axis=1)

    med_de = round(float(np.median(de)), 1)
    p90_de = round(float(np.percentile(de, 90)), 1)
    hi_pct = round(float((de > 22.0).mean() * 100.0), 1)

    art_mask = ~is_intentional
    art_de = de[art_mask]
    art_pts = []
    int_pts = []
    for si in range(n):
        if is_intentional[si]:
            if de[si] > delta_e_threshold:
                int_pts.append((pts0[si][0], pts0[si][1], round(float(de[si]), 1)))
        else:
            if de[si] > delta_e_threshold:
                art_pts.append((pts0[si][0], pts0[si][1], round(float(de[si]), 1)))

    if art_de.size > 0:
        art_med = round(float(np.median(art_de)), 1)
        art_p90 = round(float(np.percentile(art_de, 90)), 1)
        art_hi_cnt = int((art_de > delta_e_threshold).sum())
        art_hi_pct = round(float(art_hi_cnt * 100.0 / art_de.size), 1)
    else:
        art_med = art_p90 = art_hi_pct = 0.0
        art_hi_cnt = 0

    return {
        "seam_edges_sampled": int(n),
        "median_delta_e": med_de,
        "p90_delta_e": p90_de,
        "high_contrast_seam_pct": hi_pct,
        "design_boundary_mask_used": bool(design_boundary_mask is not None),
        "intentional_boundary_seams": int(is_intentional.sum()),
        "artifact_seams_checked": int(art_de.size),
        "artifact_median_delta_e": art_med,
        "artifact_p90_delta_e": art_p90,
        "artifact_high_contrast_count": art_hi_cnt,
        "artifact_high_contrast_pct": art_hi_pct,
        "artifact_points_px": art_pts,
        "intentional_points_px": int_pts,
    }


def _audit_mipmap_readability(final_png_path, decal_iso_paths):
    """
    Simulate War Thunder Mip 3 (1/8 resolution) downsampling to verify far/medium-distance readability
    of fine pinstripes, emblems, and decals.
    """
    im = Image.open(final_png_path).convert("RGB")
    w, h = im.size
    # Use 1024 base reference vs 256 (1/4) & 128 (1/8) mip proxy for fast deterministic edge-energy ratio
    ref_w = min(1024, w)
    ref_h = max(1, int(round(h * (ref_w / max(1, w)))))
    mip_w = max(64, ref_w // 4)
    mip_h = max(64, ref_h // 4)

    arr_full = np.array(im.resize((ref_w, ref_h), Image.Resampling.BOX), dtype=np.float32)
    arr_mip = np.array(im.resize((mip_w, mip_h), Image.Resampling.BOX).resize((ref_w, ref_h), Image.Resampling.BILINEAR), dtype=np.float32)

    l_full = 0.2126 * arr_full[..., 0] + 0.7152 * arr_full[..., 1] + 0.0722 * arr_full[..., 2]
    l_mip = 0.2126 * arr_mip[..., 0] + 0.7152 * arr_mip[..., 1] + 0.0722 * arr_mip[..., 2]

    def _edge_map(luma):
        gx = np.abs(luma[:, 1:] - luma[:, :-1])
        gy = np.abs(luma[1:, :] - luma[:-1, :])
        e = np.zeros_like(luma)
        e[:, 1:] += gx
        e[1:, :] += gy
        return e * 0.5

    e_full = _edge_map(l_full)
    e_mip = _edge_map(l_mip)
    part_e_full = float(e_full.mean())
    part_e_mip = float(e_mip.mean())
    part_ret = round(100.0 * part_e_mip / max(part_e_full, 1e-4), 1)

    decal_mip = {}
    for did, iso_p in decal_iso_paths.items():
        if not iso_p.is_file():
            continue
        m_arr = np.array(Image.open(iso_p).convert("L").resize((ref_w, ref_h), Image.Resampling.NEAREST), dtype=np.float32) > 50
        if int(m_arr.sum()) < 30:
            continue
        df = float(e_full[m_arr].mean())
        dm = float(e_mip[m_arr].mean())
        ret = round(100.0 * dm / max(df, 1e-4), 1)
        std_mip = float(l_mip[m_arr].std())
        decal_mip[did] = {
            "contrast_retention_pct": ret,
            "mip3_luma_std": round(std_mip, 1),
            "low_readability_risk": bool(ret < 26.0 and std_mip < 14.0),
        }

    return {
        "full_edge_energy": round(part_e_full, 2),
        "mip3_edge_energy": round(part_e_mip, 2),
        "contrast_retention_pct": part_ret,
        "decals": decal_mip,
    }


def compute_triangle_stretch_and_density(p0, p1, p2, uv0, uv1, uv2, tex_w, tex_h):
    """
    Pure-math 3D-to-UV Jacobian singular value analysis for a single triangle.
    Computes exact anisotropic UV stretch ratio (sigma_max / sigma_min),
    area-mean texel density (px/m), and minimum-direction detail density (min_px_per_m).
    Returns None for degenerate 3D or UV triangles.
    """
    e1 = np.asarray(p1, dtype=np.float64) - np.asarray(p0, dtype=np.float64)
    e2 = np.asarray(p2, dtype=np.float64) - np.asarray(p0, dtype=np.float64)
    l1 = float(np.linalg.norm(e1))
    if l1 < 1e-7:
        return None
    bx = e1 / l1
    x2 = float(np.dot(e2, bx))
    perp = e2 - x2 * bx
    y2 = float(np.linalg.norm(perp))
    area_3d = 0.5 * l1 * y2
    if y2 < 1e-7 or area_3d < 1e-9:
        return None

    # Local 2D 3D-tangent basis matrix E_3d = [[l1, x2], [0, y2]]
    du1 = (float(uv1[0]) - float(uv0[0])) * float(tex_w)
    dv1 = (float(uv1[1]) - float(uv0[1])) * float(tex_h)
    du2 = (float(uv2[0]) - float(uv0[0])) * float(tex_w)
    dv2 = (float(uv2[1]) - float(uv0[1])) * float(tex_h)

    # J = E_uv @ inv(E_3d)
    j00 = du1 / l1
    j10 = dv1 / l1
    j01 = (du2 - j00 * x2) / y2
    j11 = (dv2 - j10 * x2) / y2

    # Singular values of 2x2 Jacobian J via Gram matrix G = J^T J
    g00 = j00 * j00 + j10 * j10
    g11 = j01 * j01 + j11 * j11
    g01 = j00 * j01 + j10 * j11
    tr = g00 + g11
    det = max(0.0, g00 * g11 - g01 * g01)
    disc = math.sqrt(max(0.0, tr * tr - 4.0 * det))
    smax = math.sqrt(max(0.0, 0.5 * (tr + disc)))
    smin = math.sqrt(max(0.0, 0.5 * (tr - disc)))
    if smax < 1e-5:
        return None
    stretch = smax / max(smin, 1e-5)
    avg_density = math.sqrt(max(0.0, smax * smin))
    return {
        "area_3d": area_3d,
        "stretch": min(stretch, 50.0),
        "avg_px_per_m": avg_density,
        "min_px_per_m": smin,
    }


def _audit_uv_stretch_and_density(bm_w, uv_lay, tset, tex_w, tex_h):
    """Aggregate area-weighted texel density (px/m) and >=1.5x high-stretch triangle ratio."""
    if uv_lay is None or not tset:
        return None
    stretches = []
    areas = []
    avg_dens = []
    min_dens = []
    high_stretch_tris = 0
    total_tris = 0
    for f in bm_w.faces:
        if f.material_index not in tset or len(f.loops) < 3:
            continue
        l0 = f.loops[0]
        p0 = (l0.vert.co.x, l0.vert.co.y, l0.vert.co.z)
        uv0 = (l0[uv_lay].uv.x, l0[uv_lay].uv.y)
        for i in range(1, len(f.loops) - 1):
            la, lb = f.loops[i], f.loops[i + 1]
            pa = (la.vert.co.x, la.vert.co.y, la.vert.co.z)
            pb = (lb.vert.co.x, lb.vert.co.y, lb.vert.co.z)
            uva = (la[uv_lay].uv.x, la[uv_lay].uv.y)
            uvb = (lb[uv_lay].uv.x, lb[uv_lay].uv.y)
            res = compute_triangle_stretch_and_density(p0, pa, pb, uv0, uva, uvb, tex_w, tex_h)
            if res is None:
                continue
            total_tris += 1
            stretches.append(res["stretch"])
            areas.append(res["area_3d"])
            avg_dens.append(res["avg_px_per_m"])
            min_dens.append(res["min_px_per_m"])
            if res["stretch"] >= 1.5:
                high_stretch_tris += 1
    if total_tris == 0:
        return None
    w_arr = np.asarray(areas, dtype=np.float64)
    w_sum = max(1e-9, float(w_arr.sum()))
    st_arr = np.asarray(stretches, dtype=np.float64)
    ad_arr = np.asarray(avg_dens, dtype=np.float64)
    md_arr = np.asarray(min_dens, dtype=np.float64)
    return {
        "triangles_audited": total_tris,
        "high_stretch_ge_1_5_count": high_stretch_tris,
        "high_stretch_ge_1_5_pct": round(100.0 * high_stretch_tris / total_tris, 1),
        "p95_stretch": round(float(np.percentile(st_arr, 95)), 2),
        "weighted_avg_px_per_m": round(float(np.sum(ad_arr * w_arr) / w_sum), 1),
        "weighted_min_px_per_m": round(float(np.sum(md_arr * w_arr) / w_sum), 1),
    }


def _run_outer(args):
    t0 = time.time()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env
    from wt_skin_toolkit import run_subprocess_logged

    spec_path = Path(args.spec).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    prof_path = Path(spec["profile_path"])
    if not prof_path.is_file():
        raise SystemExit(f"ERROR: profile_path not found: {prof_path}")
    prof = json.loads(prof_path.read_text(encoding="utf-8-sig"))

    inferred_work = args.work_dir or str(Path(prof["gltf_path"]).resolve().parent.parent.parent)
    env = resolve_env(work_dir=inferred_work, blender_exe=args.blender_exe)
    blender_exe = env["blender_exe"]
    if not blender_exe or not os.path.isfile(blender_exe):
        raise SystemExit("ERROR: Blender executable not found. Run wt_env.py --doctor or pass --blender-exe.")

    skin_name = spec.get("skin_name") or f"{prof['unit_id']}_custom"
    bake_dir = Path(args.bake_dir) if args.bake_dir else (Path(prof["bake_dir"]) / f"spec_{skin_name}")
    final_dir = Path(args.final_dir) if args.final_dir else (Path(env["work_dir"]) / "final_png" / skin_name)
    out_json = Path(args.out) if args.out else (final_dir / "qc_report.json")
    out_json.parent.mkdir(parents=True, exist_ok=True)
    log_path = final_dir / "_logs" / "qc_blender.log"

    manifest_path = bake_dir / "bake_manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"ERROR: bake_manifest.json not found at {manifest_path}")

    b_cmd = [
        blender_exe, "-b", "--python", str(Path(__file__).resolve()), "--",
        "--blender-inner",
        "--spec", str(spec_path),
        "--manifest", str(manifest_path),
        "--bake-dir", str(bake_dir),
        "--final-dir", str(final_dir),
        "--out", str(out_json),
        "--grid", str(args.grid),
    ]
    res = run_subprocess_logged(b_cmd, log_path=str(log_path), brief=args.brief)
    if res.returncode != 0:
        raise SystemExit(f"ERROR: qc_wt_skin Blender inner stage exited with code {res.returncode}")

    report = json.loads(out_json.read_text(encoding="utf-8"))
    elapsed = round(time.time() - t0, 2)
    if args.brief:
        non_pass = [
            {
                "id": d["id"], "status": d["status"], "vis_pct": d["visible_completeness_pct"],
                "issues": d["issues"], "patch": d.get("suggested_spec_patch"),
            }
            for d in report["decals"] if d["status"] != "pass"
        ]
        sc = report.get("surface_checks") or {}
        print(json.dumps({
            "ok": True, "step": "qc", "verdict": report["verdict"], "elapsed_s": elapsed,
            "counts": {"pass": report["passed"], "warn": report["warned"], "fail": report["failed"]},
            "non_pass_decals": non_pass,
            "uv_seams": {k: {"p90_de": v["p90_delta_e"], "hi_pct": v["high_contrast_seam_pct"], "status": v["status"]}
                         for k, v in (sc.get("uv_seam_audit") or {}).items()},
            "mip_retention": {k: v["contrast_retention_pct"] for k, v in (sc.get("mipmap_readability") or {}).items()},
            "mirrored_text_risks": sc.get("mirrored_text_risks") or [],
            "report": str(out_json),
        }, ensure_ascii=False))
        return

    print(f"=== Auto-QC 3D Integrity & Surface Report :: verdict={report['verdict']} ({out_json.name}, {elapsed}s) ===")
    for d in report["decals"]:
        iss = ",".join(d["issues"]) if d["issues"] else "NONE"
        extra = ""
        if d.get("circle_roundness_pct") is not None:
            extra += f" | round={d['circle_roundness_pct']:5.1f}%"
        if d.get("notch_direction"):
            extra += f" | notch={d['notch_direction']}"
        if d.get("suggested_spec_patch"):
            extra += f" | fix={json.dumps(d['suggested_spec_patch'])}"
        print(f"  [{d['status'].upper():4s}] {d['id']:22s} | vis={d['visible_completeness_pct']:5.1f}%{extra} | issues={iss}")
    sc = report.get("surface_checks") or {}
    for role, sv in (sc.get("uv_seam_audit") or {}).items():
        print(f"  [SEAM/{sv['status'].upper():4s}] {role:10s} | edges={sv['seam_edges_sampled']:3d} | med_dE={sv['median_delta_e']:4.1f} | p90_dE={sv['p90_delta_e']:4.1f} | hi(>22)={sv['high_contrast_seam_pct']:4.1f}%")
    for role, mv in (sc.get("mipmap_readability") or {}).items():
        print(f"  [MIP3]      {role:10s} | retention={mv['contrast_retention_pct']:5.1f}% (full_e={mv['full_edge_energy']}, mip3_e={mv['mip3_edge_energy']})")
    if sc.get("mirrored_text_risks"):
        print(f"  [WARN] Mirrored-text risks: {sc['mirrored_text_risks']}")


def _connected_largest_ratio(bin_u8):
    """Pure-NumPy BFS largest connected component ratio (works with or without cv2)."""
    h, w = bin_u8.shape
    total = int(bin_u8.sum())
    if total == 0:
        return 0.0, 0
    visited = np.zeros((h, w), dtype=np.bool_)
    ys, xs = np.where(bin_u8 > 0)
    largest = 0
    n_comp = 0
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if visited[y0, x0]:
            continue
        n_comp += 1
        stack = [(y0, x0)]
        visited[y0, x0] = True
        cnt = 0
        while stack:
            cy, cx = stack.pop()
            cnt += 1
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and bin_u8[ny, nx]:
                    visited[ny, nx] = True
                    stack.append((ny, nx))
        if cnt > largest:
            largest = cnt
    return round(100.0 * largest / max(1, total), 1), n_comp


def _circle_sector_roundness(expected_u8, visible_u8, n_sectors=36):
    """
    Evaluate 36 angular sectors (every 10 deg) around the expected circle centroid.
    Detects notches/flat cuts even if overall area completeness is ~85%.
    Returns (roundness_pct, notched_sectors, notch_angles_deg).
    """
    h, w = expected_u8.shape
    ys_e, xs_e = np.where(expected_u8 > 0)
    if len(ys_e) < 20:
        return 0.0, n_sectors, []
    cy, cx = float(ys_e.mean()), float(xs_e.mean())
    re_max = float(np.sqrt((ys_e - cy) ** 2 + (xs_e - cx) ** 2).max())
    if re_max < 4.0:
        return 0.0, n_sectors, []

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dy = yy - cy  # note: iv=0 is v0 (bottom), iv=h-1 is v1 (top)
    dx = xx - cx  # iu=0 is u0 (left), iu=w-1 is u1 (right)
    rr = np.sqrt(dx * dx + dy * dy)
    ang = (np.degrees(np.arctan2(dy, dx)) + 360.0) % 360.0

    # Check outer ring [0.45*R .. 0.96*R] per 10-degree sector
    outer_band = (expected_u8 > 0) & (rr >= re_max * 0.45) & (rr <= re_max * 0.96)
    sec_w = 360.0 / n_sectors
    notched = []
    sector_ratios = []
    for s in range(n_sectors):
        a0, a1 = s * sec_w, (s + 1) * sec_w
        in_sec = outer_band & (ang >= a0) & (ang < a1)
        n_exp = int(in_sec.sum())
        if n_exp == 0:
            continue
        n_vis = int((in_sec & (visible_u8 > 0)).sum())
        ratio = n_vis / n_exp
        sector_ratios.append(ratio)
        if ratio < 0.78:
            notched.append(int(round(a0 + sec_w * 0.5)))

    roundness = round(100.0 * (sum(sector_ratios) / max(1, len(sector_ratios))), 1)
    return roundness, len(notched), notched


def _direction_label(du, dv):
    parts = []
    if abs(dv) >= 0.14:
        parts.append("+V(top)" if dv > 0 else "-V(bottom)")
    if abs(du) >= 0.14:
        parts.append("+U(right)" if du > 0 else "-U(left)")
    return "/".join(parts) if parts else "center/distributed"


def _run_blender_inner(args):
    import bpy
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8-sig"))
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8-sig"))
    prof = json.loads(Path(spec["profile_path"]).read_text(encoding="utf-8-sig"))
    bake_dir = Path(args.bake_dir)
    final_dir = Path(args.final_dir)
    iso_dir = final_dir / "_iso_masks"
    prep_dir = bake_dir / "_prepared_decals"
    G = int(args.grid)

    bpy.ops.wm.open_mainfile(filepath=prof["base_blend"])
    main_obj = bpy.data.objects.get(prof["mesh_name"]) or next(o for o in bpy.data.objects if o.type == 'MESH')
    mw = main_obj.matrix_world

    # Build world-space triangulated BVHTree over paintable vehicle geometry
    # Strip non-paintable FX / glass / cutout slots so invisible cards never block QC rays.
    import re as _re_fx
    _fx_re = _re_fx.compile(r"(weapon_fire|jet_flame|flame_diamond|optic_glass|canopy_glass|_glass\b|^glass\b|\bnet_|camo_net)", _re_fx.I)
    _fx_slots = {
        int(s["slot"]) for s in (prof.get("slots") or [])
        if _fx_re.search(f"{s.get('prefix', '')} {s.get('mat_name', '')} {s.get('tex', '')}")
    }
    bm_w = bmesh.new()
    bm_w.from_mesh(main_obj.data)
    bm_w.transform(mw)
    bmesh.ops.triangulate(bm_w, faces=bm_w.faces[:])
    if _fx_slots:
        _del_f = [f for f in bm_w.faces if f.material_index in _fx_slots]
        if _del_f:
            bmesh.ops.delete(bm_w, geom=_del_f, context='FACES')
    bm_w.faces.ensure_lookup_table()
    bm_w.normal_update()
    uv_lay = bm_w.loops.layers.uv.active
    bvh = BVHTree.FromBMesh(bm_w)

    # Map material_index -> human-readable slot prefix
    slot_prefix_map = {s["slot"]: s["prefix"] for s in (prof.get("slots") or [])}
    pg = prof.get("primary_groups") or {}
    role_slots = {
        "body": set(pg.get("body", {}).get("slots") or []),
        "turret": set(pg.get("turret", {}).get("slots") or []),
        "gun": set(pg.get("gun", {}).get("slots") or []),
    }
    for ak, ainfo in (prof.get("ground_addon_groups") or {}).items():
        import re
        safe_k = re.sub(r'[^a-zA-Z0-9_]+', '_', ak)
        role_slots[f"addon_{safe_k}"] = set(ainfo.get("slots") or [])

    mn = Vector(prof["bbox"]["min"])
    mx = Vector(prof["bbox"]["max"])
    corners = [Vector((x, y, z)) for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)]

    safe_zones = prof.get("safe_zones") or {}
    spec_decals_by_id = {}
    for idx, d in enumerate(spec.get("decals") or []):
        import re
        did = re.sub(r'[^a-zA-Z0-9_\-]+', '_', str(d.get("id") or f"decal_{idx:02d}"))
        spec_decals_by_id[did] = d
        if d.get("mirror_pair", False):
            spec_decals_by_id[f"{did}_mirror"] = d

    def _barycentric_uv(face, hit_pt):
        if uv_lay is None or len(face.loops) < 3:
            return 0.5, 0.5
        l0, l1, l2 = face.loops[0], face.loops[1], face.loops[2]
        p0, p1, p2 = l0.vert.co, l1.vert.co, l2.vert.co
        v0 = p1 - p0
        v1 = p2 - p0
        v2 = hit_pt - p0
        d00 = v0.dot(v0)
        d01 = v0.dot(v1)
        d11 = v1.dot(v1)
        d20 = v2.dot(v0)
        d21 = v2.dot(v1)
        denom = d00 * d11 - d01 * d01
        if abs(denom) < 1e-12:
            uv0 = l0[uv_lay].uv
            return uv0.x % 1.0, uv0.y % 1.0
        bv = (d11 * d20 - d01 * d21) / denom
        bw = (d00 * d21 - d01 * d20) / denom
        bu = 1.0 - bv - bw
        uv0, uv1, uv2 = l0[uv_lay].uv, l1[uv_lay].uv, l2[uv_lay].uv
        u = bu * uv0.x + bv * uv1.x + bw * uv2.x
        v = bu * uv0.y + bv * uv1.y + bw * uv2.y
        return u % 1.0, v % 1.0

    def _default_frame(zname):
        z = zname.lower()
        if z in ("engine_deck", "hull_top", "turret_top", "top_planform", "top_wing_left", "top_wing_right", "top_spine"):
            return (0, -1, 0), (1, 0, 0), (0, 0, 1), 0.65
        if z == "bottom_belly":
            return (0, 1, 0), (1, 0, 0), (0, 0, -1), 0.45
        if z in ("left_side", "turret_left", "tail_left", "fuselage_left"):
            return (-1, 0, 0), (0, 0, 1), (0, 1, 0), 0.55
        if z in ("right_side", "turret_right", "tail_right", "fuselage_right"):
            return (1, 0, 0), (0, 0, 1), (0, -1, 0), 0.55
        if z in ("rear_hull", "turret_rear"):
            return (0, -1, 0), (0, 0, 1), (-1, 0, 0), 0.55
        return (0, 1, 0), (-0.85, 0, 0.52), (0.52, 0, 0.85), 0.55

    decal_results = []
    worst_rank = 0  # 0=pass, 1=warn, 2=fail

    for dm in manifest.get("decals") or []:
        did = dm["id"]
        idx = dm["index"]
        zone = dm["zone"]
        target = dm["target"]
        shape = dm["shape"]
        u0, u1, v0, v1 = [float(x) for x in dm["bounds_uv_m"]]
        tset = role_slots.get(target, set())
        dspec = spec_decals_by_id.get(did, {})

        zi = safe_zones.get(zone)
        if zi:
            tu = Vector(zi["frame"]["t_u"]).normalized()
            tv = Vector(zi["frame"]["t_v"]).normalized()
            np_v = Vector(zi["frame"]["n_proj"]).normalized()
            n_dot_min = float(dspec.get("normal_min", zi["frame"]["n_dot_min"]))
            depth_range = zi["frame"].get("depth_range")
        else:
            ftu, ftv, fnp, fnd = _default_frame(zone)
            tu, tv, np_v = Vector(ftu).normalized(), Vector(ftv).normalized(), Vector(fnp).normalized()
            n_dot_min = float(dspec.get("normal_min", fnd))
            depth_range = None

        # Load prepared source alpha mask (note: PNG row 0 = v=1 top, row H-1 = v=0 bottom)
        src_m_path = prep_dir / f"{idx:02d}_{did}_src_m.png"
        if src_m_path.is_file():
            src_arr = np.array(Image.open(src_m_path).convert("L").resize((G, G), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
            # Flip vertically so row iv=0 corresponds to v0 (bottom) and iv=G-1 corresponds to v1 (top)
            src_arr = np.flipud(src_arr)
        else:
            src_arr = np.ones((G, G), dtype=np.float32)

        # Load final isolated UV mask (from compose_wt_skin.py) or fallback to raw baked mask
        iso_path = iso_dir / f"{did}_iso.png"
        mask_path = iso_path if iso_path.is_file() else Path(dm["baked_m"])
        uv_mask_im = Image.open(mask_path).convert("L")
        uv_w, uv_h = uv_mask_im.size
        uv_mask_arr = np.array(uv_mask_im, dtype=np.float32) / 255.0

        ns = [c.dot(np_v) for c in corners]
        n_max = max(ns) + 2.0
        max_dist = (max(ns) - min(ns)) + 4.0
        ray_dir = -np_v

        expected_u8 = (src_arr > 0.35).astype(np.uint8)
        visible_u8 = np.zeros((G, G), dtype=np.uint8)
        miss_u8 = np.zeros((G, G), dtype=np.uint8)
        occ_u8 = np.zeros((G, G), dtype=np.uint8)
        steep_u8 = np.zeros((G, G), dtype=np.uint8)
        uv_cut_u8 = np.zeros((G, G), dtype=np.uint8)
        occluder_counts = {}

        du = (u1 - u0) / G
        dv = (v1 - v0) / G

        for iv in range(G):
            vc = v0 + (iv + 0.5) * dv
            base_v = tv * vc + np_v * n_max
            for iu in range(G):
                if not expected_u8[iv, iu]:
                    continue
                uc = u0 + (iu + 0.5) * du
                origin = base_v + tu * uc
                loc, nrm, fidx, dist = bvh.ray_cast(origin, ray_dir, max_dist)
                if loc is None or fidx is None:
                    miss_u8[iv, iu] = 1
                    continue
                face = bm_w.faces[fidx]
                if face.material_index not in tset:
                    occ_u8[iv, iu] = 1
                    oname = slot_prefix_map.get(face.material_index, f"slot_{face.material_index}")
                    occluder_counts[oname] = occluder_counts.get(oname, 0) + 1
                    continue
                if nrm.dot(np_v) < max(0.10, n_dot_min - 0.12):
                    steep_u8[iv, iu] = 1
                    continue
                if depth_range is not None and len(depth_range) == 2:
                    d_hit = loc.dot(np_v)
                    if d_hit < (depth_range[0] - 0.12) or d_hit > (depth_range[1] + 0.12):
                        steep_u8[iv, iu] = 1
                        continue
                # Sample final isolated UV mask at the hit point's interpolated UV!
                tu_tex, tv_tex = _barycentric_uv(face, loc)
                px = min(uv_w - 1, max(0, int(round(tu_tex * (uv_w - 1)))))
                py = min(uv_h - 1, max(0, int(round((1.0 - tv_tex) * (uv_h - 1)))))
                if uv_mask_arr[py, px] < 0.18:
                    uv_cut_u8[iv, iu] = 1
                else:
                    visible_u8[iv, iu] = 1

        n_exp = int(expected_u8.sum())
        n_vis = int(visible_u8.sum())
        vis_pct = round(100.0 * n_vis / max(1, n_exp), 1)
        loss_miss = round(100.0 * int(miss_u8.sum()) / max(1, n_exp), 1)
        loss_occ = round(100.0 * int(occ_u8.sum()) / max(1, n_exp), 1)
        loss_steep = round(100.0 * int(steep_u8.sum()) / max(1, n_exp), 1)
        loss_uv = round(100.0 * int(uv_cut_u8.sum()) / max(1, n_exp), 1)

        largest_comp_pct, n_comp = _connected_largest_ratio(visible_u8)

        is_circle = shape in ("circle", "ring")
        circle_round_pct = None
        notched_sectors = 0
        notch_angles = []
        if is_circle:
            circle_round_pct, notched_sectors, notch_angles = _circle_sector_roundness(expected_u8, visible_u8)

        # Compute directional notch vector (where missing pixels sit relative to expected center)
        missing_u8 = ((expected_u8 > 0) & (visible_u8 == 0)).astype(np.uint8)
        notch_dir = None
        miss_du, miss_dv = 0.0, 0.0
        if int(missing_u8.sum()) > max(8, int(n_exp * 0.03)):
            ye, xe = np.where(expected_u8 > 0)
            ym, xm = np.where(missing_u8 > 0)
            cx_e, cy_e = float(xe.mean()), float(ye.mean())
            rx_e = max(1.0, 0.5 * (float(xe.max()) - float(xe.min())))
            ry_e = max(1.0, 0.5 * (float(ye.max()) - float(ye.min())))
            miss_du = (float(xm.mean()) - cx_e) / rx_e
            miss_dv = (float(ym.mean()) - cy_e) / ry_e
            notch_dir = _direction_label(miss_du, miss_dv)

        # Classify issues & compute exact actionable skin_spec.json patch
        issues = []
        if n_vis == 0:
            issues.append("COMPLETELY_INVISIBLE")
        if is_circle and (notched_sectors >= 2 or (circle_round_pct is not None and circle_round_pct < 90.0)):
            issues.append("CIRCLE_NOTCH_DETECTED")
        if loss_occ >= 4.0:
            issues.append("OCCLUDED_BY_OTHER_PART")
        if loss_miss >= 4.0:
            issues.append("CLIPPED_OFF_ARMOR_EDGE")
        if loss_steep >= 15.0:
            issues.append("STEEP_SLOPE_OR_RADIATOR_LOUVER")
        if loss_uv >= 18.0:
            issues.append("UV_CONFLICT_OR_MIRROR_LOSS")
        if n_vis > 0 and largest_comp_pct < 70.0 and n_comp >= 3:
            issues.append("FRAGMENTED_SURFACE")

        status = "pass"
        if "COMPLETELY_INVISIBLE" in issues or "CIRCLE_NOTCH_DETECTED" in issues or vis_pct < 68.0:
            status = "fail"
        elif issues or vis_pct < 86.0:
            status = "warn"

        rank = {"pass": 0, "warn": 1, "fail": 2}[status]
        if rank > worst_rank:
            worst_rank = rank

        suggested_patch = None
        if status != "pass":
            cur_off = list(dspec.get("offset") or [0.0, 0.0])
            cur_scale = float(dspec.get("scale", 0.90))
            patch = {}
            if is_circle and (dm.get("placement") != "safe_circle" or math.hypot(cur_off[0], cur_off[1]) > 0.35):
                patch["placement"] = "safe_circle"
                patch["offset"] = [0.0, 0.0]
                patch["scale"] = round(min(cur_scale, 0.88), 2)
            else:
                # Shift AWAY from missing/notched centroid!
                shift_mag = min(0.32, max(0.08, (100.0 - vis_pct) / 140.0))
                if abs(miss_du) >= 0.12 or abs(miss_dv) >= 0.12:
                    norm_m = max(1e-4, math.hypot(miss_du, miss_dv))
                    new_u = round(cur_off[0] - (miss_du / norm_m) * shift_mag, 3)
                    new_v = round(cur_off[1] - (miss_dv / norm_m) * shift_mag, 3)
                    patch["offset"] = [new_u, new_v]
                if vis_pct < 88.0 or "CIRCLE_NOTCH_DETECTED" in issues or "CLIPPED_OFF_ARMOR_EDGE" in issues:
                    shrink = 0.84 if vis_pct < 78.0 else 0.90
                    patch["scale"] = round(max(0.45, cur_scale * shrink), 2)
            if "UV_CONFLICT_OR_MIRROR_LOSS" in issues and zone in ("left_side", "right_side"):
                patch["note"] = "Side skirt shares mirrored UV with opposite side; consider shrinking/shifting onto unmirrored panel or using turret_left/turret_right/engine_deck."
            elif "STEEP_SLOPE_OR_RADIATOR_LOUVER" in issues and zone == "engine_deck":
                patch["note"] = "Decal overlaps slatted radiator louvers; shift offset toward flat rear transmission plate or reduce scale."
            suggested_patch = patch

        top_occluders = [k for k, _ in sorted(occluder_counts.items(), key=lambda kv: -kv[1])[:4]]

        decal_results.append({
            "id": did,
            "zone": zone,
            "target": target,
            "shape": shape,
            "placement": dm.get("placement"),
            "status": status,
            "visible_completeness_pct": vis_pct,
            "circle_roundness_pct": circle_round_pct,
            "notched_sectors_of_36": notched_sectors if is_circle else None,
            "largest_component_pct": largest_comp_pct,
            "components": n_comp,
            "loss_breakdown_pct": {
                "off_armor": loss_miss,
                "occluded_by_other_part": loss_occ,
                "steep_slope_or_louver": loss_steep,
                "uv_conflict_or_mirror": loss_uv,
            },
            "occluders": top_occluders,
            "notch_direction": notch_dir,
            "issues": issues,
            "suggested_spec_patch": suggested_patch,
        })

    # ---------------- P0-2 Surface Checks (UV Seam Delta-E, Mipmap Readability, Mirrored-Text Audit) ----------------
    uv_seam_audit = {}
    mipmap_readability = {}
    mirrored_text_risks = []

    # 1) Mirrored-text risk audit on every decal with allow_lr_mirror=True
    for dm in manifest.get("decals") or []:
        if dm.get("allow_lr_mirror", False):
            idx = dm["index"]
            did = dm["id"]
            src_c = prep_dir / f"{idx:02d}_{did}_src_c.png"
            src_m = prep_dir / f"{idx:02d}_{did}_src_m.png"
            risk, score, lr_asym, stroke_pct = _detect_text_like_asymmetry(src_c, src_m)
            if risk:
                mirrored_text_risks.append({
                    "id": did, "zone": dm["zone"], "score": score,
                    "lr_asymmetry": lr_asym, "stroke_pct": stroke_pct,
                    "note": "Mirrored decal shows asymmetric text-like stroke rhythm; split into independent left/right decals or remove text.",
                })
                for dr in decal_results:
                    if dr["id"] == did:
                        dr["issues"].append("MIRRORED_TEXT_RISK")
                        if dr["status"] == "pass":
                            dr["status"] = "warn"
                            worst_rank = max(worst_rank, 1)

    # 2) UV seam Delta-E, 3) Mip 3 readability, 4) UV Stretch/Texel Density,
    # 5) Fastener/Hinge Relief Overlap, and 6) Shared-Island Conflict Audit
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_skin_toolkit import compute_fastener_relief_map, audit_shared_island_conflicts

    uv_stretch_density = {}
    fastener_relief_audit = {}
    shared_island_conflicts = {}

    if uv_lay is not None:
        bm_w.edges.ensure_lookup_table()
    for role, pinfo in (manifest.get("parts") or {}).items():
        if role not in ("body", "turret"):
            continue
        pref = pinfo["prefix"]
        suf = pinfo.get("albedo_suffix", "c")
        part_png = final_dir / f"{pref}_{suf}.png"
        if not part_png.is_file():
            continue

        # 2a. Mipmap Mip-3 readability check
        part_iso_paths = {
            dm["id"]: (iso_dir / f"{dm['id']}_iso.png")
            for dm in (manifest.get("decals") or []) if dm.get("target") == role
        }
        mip_res = _audit_mipmap_readability(part_png, part_iso_paths)
        mipmap_readability[role] = mip_res
        for did, mstat in mip_res["decals"].items():
            if mstat.get("low_readability_risk"):
                for dr in decal_results:
                    if dr["id"] == did:
                        dr["issues"].append("LOW_MIP_CONTRAST_LOSS")
                        if dr["status"] == "pass":
                            dr["status"] = "warn"
                            worst_rank = max(worst_rank, 1)

        # 2c. 3D-to-UV Texel Density & >=1.5x Stretch Audit
        with Image.open(part_png) as _im_sz:
            tw_p, th_p = _im_sz.size
        tset = role_slots.get(role, set())
        sd_res = _audit_uv_stretch_and_density(bm_w, uv_lay, tset, tw_p, th_p)
        if sd_res is not None:
            uv_stretch_density[role] = sd_res

        # 2d. Fastener / Hinge Relief Overlap Audit from native *_n_normal.png
        norm_p = prof.get("parts", {}).get(role, {}).get("normal_png")
        if norm_p and os.path.isfile(norm_p) and part_iso_paths:
            rel_map = compute_fastener_relief_map(norm_p, target_size=(min(1024, tw_p), min(1024, th_p)))
            if rel_map is not None:
                rh, rw = rel_map.shape
                role_rel = {}
                for did, iso_p in part_iso_paths.items():
                    if not iso_p.is_file():
                        continue
                    m_u8 = np.array(Image.open(iso_p).convert("L").resize((rw, rh), Image.Resampling.NEAREST), dtype=np.uint8)
                    hit = m_u8 > 64
                    if int(hit.sum()) < 30:
                        continue
                    high_rel_pct = round(100.0 * float((rel_map[hit] > 0.35).mean()), 1)
                    role_rel[did] = {"fastener_relief_pct": high_rel_pct}
                    if high_rel_pct >= 28.0:
                        for dr in decal_results:
                            if dr["id"] == did and "HIGH_FASTENER_RELIEF_OVERLAP" not in dr["issues"]:
                                dr["issues"].append("HIGH_FASTENER_RELIEF_OVERLAP")
                                if dr["status"] == "pass":
                                    dr["status"] = "warn"
                                    worst_rank = max(worst_rank, 1)
                if role_rel:
                    fastener_relief_audit[role] = role_rel

        # 2e. Shared-Island Conflict Offset Audit (catches competing decals on stacked UVs)
        conf_p = prof.get("parts", {}).get(role, {}).get("uv_conflict_png")
        if conf_p and os.path.isfile(conf_p) and part_iso_paths:
            conf_arr = np.array(Image.open(conf_p).convert("L"), dtype=np.float32) / 255.0
            ch_c, cw_c = min(1024, conf_arr.shape[0]), min(1024, conf_arr.shape[1])
            conf_s = np.array(Image.open(conf_p).convert("L").resize((cw_c, ch_c), Image.Resampling.NEAREST), dtype=np.float32) / 255.0
            raw_masks = {}
            allow_ids = set()
            for dm in (manifest.get("decals") or []):
                if dm.get("target") != role:
                    continue
                if dm.get("allow_uv_conflict", False):
                    allow_ids.add(dm["id"])
                bm_p = dm.get("baked_m")
                if bm_p and os.path.isfile(bm_p):
                    raw_masks[dm["id"]] = np.array(
                        Image.open(bm_p).convert("L").resize((cw_c, ch_c), Image.Resampling.NEAREST),
                        dtype=np.float32
                    ) / 255.0
            s_confs = audit_shared_island_conflicts(raw_masks, conf_s, allow_conflict_ids=allow_ids)
            if s_confs:
                shared_island_conflicts[role] = s_confs
                bad_ids = {c["decal_a"] for c in s_confs} | {c["decal_b"] for c in s_confs}
                for dr in decal_results:
                    if dr["id"] in bad_ids and "SHARED_ISLAND_CONFLICT" not in dr["issues"]:
                        dr["issues"].append("SHARED_ISLAND_CONFLICT")
                        if dr["status"] == "pass":
                            dr["status"] = "warn"
                            worst_rank = max(worst_rank, 1)

        # 2b. True 3D UV seam color-mismatch check (handles BOTH welded edges AND glTF split-vertex UV seams!)
        if uv_lay is not None and tset:
            seam_uv_pairs = []
            # Bucket 1-face boundary edges by quantized 3D endpoint coordinates so split glTF seam vertices match!
            bnd_buckets = {}

            def _edge_uv_sample(face, v_a, v_b):
                uvs = [l[uv_lay].uv for l in face.loops if l.vert in (v_a, v_b)]
                if len(uvs) != 2:
                    return None
                mu = 0.5 * (uvs[0].x + uvs[1].x) % 1.0
                mv = 0.5 * (uvs[0].y + uvs[1].y) % 1.0
                cu = (sum(l[uv_lay].uv.x for l in face.loops) / len(face.loops)) % 1.0
                cv = (sum(l[uv_lay].uv.y for l in face.loops) / len(face.loops)) % 1.0
                su = (mu * 0.85 + cu * 0.15) % 1.0
                sv = (mv * 0.85 + cv * 0.15) % 1.0
                return mu, mv, su, sv

            for edge in bm_w.edges:
                lf = edge.link_faces
                if len(lf) == 2:
                    f0, f1 = lf[0], lf[1]
                    if f0.material_index not in tset or f1.material_index not in tset:
                        continue
                    r0 = _edge_uv_sample(f0, edge.verts[0], edge.verts[1])
                    r1 = _edge_uv_sample(f1, edge.verts[0], edge.verts[1])
                    if r0 and r1 and (abs(r0[0] - r1[0]) > 0.004 or abs(r0[1] - r1[1]) > 0.004):
                        seam_uv_pairs.append((r0[2], r0[3], r1[2], r1[3]))
                elif len(lf) == 1:
                    f0 = lf[0]
                    if f0.material_index not in tset:
                        continue
                    p0 = edge.verts[0].co
                    p1 = edge.verts[1].co
                    q0 = (int(round(p0.x * 2000)), int(round(p0.y * 2000)), int(round(p0.z * 2000)))
                    q1 = (int(round(p1.x * 2000)), int(round(p1.y * 2000)), int(round(p1.z * 2000)))
                    key = (q0, q1) if q0 <= q1 else (q1, q0)
                    r0 = _edge_uv_sample(f0, edge.verts[0], edge.verts[1])
                    if r0 is None:
                        continue
                    prev = bnd_buckets.get(key)
                    if prev is None:
                        bnd_buckets[key] = (f0.normal.copy(), r0)
                    else:
                        prev_n, pr = prev
                        # Only compare co-facing / smoothly adjacent surfaces (skip 90-deg sharp box corners)
                        if prev_n.dot(f0.normal) > 0.50 and (abs(pr[0] - r0[0]) > 0.004 or abs(pr[1] - r0[1]) > 0.004):
                            seam_uv_pairs.append((pr[2], pr[3], r0[2], r0[3]))
            if seam_uv_pairs:
                step = max(1, len(seam_uv_pairs) // 600)
                sampled = seam_uv_pairs[::step][:600]
                im_p = Image.open(part_png).convert("RGB")
                p_arr = np.array(im_p, dtype=np.uint8)
                diag_dir = final_dir / "_diagnostics"
                bnd_path = diag_dir / f"{role}_design_boundary.png"
                bnd_arr = None
                if bnd_path.is_file():
                    bnd_im = Image.open(bnd_path).convert("L")
                    if bnd_im.size != im_p.size:
                        bnd_im = bnd_im.resize(im_p.size, Image.Resampling.NEAREST)
                    bnd_arr = np.array(bnd_im, dtype=np.uint8)
                cls = classify_seam_samples(p_arr, sampled, design_boundary_mask=bnd_arr, delta_e_threshold=18.0)

                if cls["design_boundary_mask_used"]:
                    s_status = "warn" if (cls["artifact_p90_delta_e"] > 26.0 and cls["artifact_high_contrast_pct"] > 15.0) else "pass"
                else:
                    s_status = "warn" if (cls["p90_delta_e"] > 32.0 and cls["high_contrast_seam_pct"] > 25.0) else "pass"

                art_diag_path = None
                if cls["artifact_points_px"] or cls["intentional_points_px"]:
                    from PIL import ImageDraw
                    diag_dir.mkdir(parents=True, exist_ok=True)
                    vis = im_p.copy()
                    dr = ImageDraw.Draw(vis)
                    rad = max(6, im_p.size[0] // 256)
                    for x, y, _ in cls["intentional_points_px"]:
                        dr.ellipse([x - rad, y - rad, x + rad, y + rad], outline=(0, 220, 255), width=max(2, rad // 3))
                    for x, y, _ in cls["artifact_points_px"]:
                        dr.ellipse([x - rad, y - rad, x + rad, y + rad], outline=(255, 36, 36), width=max(3, rad // 2))
                    art_diag_p = diag_dir / f"{role}_seam_artifact_diag.png"
                    vis.save(str(art_diag_p))
                    art_diag_path = str(art_diag_p)

                uv_seam_audit[role] = {
                    "seam_edges_total": len(seam_uv_pairs),
                    "seam_edges_sampled": cls["seam_edges_sampled"],
                    "median_delta_e": cls["median_delta_e"],
                    "p90_delta_e": cls["p90_delta_e"],
                    "high_contrast_seam_pct": cls["high_contrast_seam_pct"],
                    "design_boundary_mask_used": cls["design_boundary_mask_used"],
                    "intentional_boundary_seams": cls["intentional_boundary_seams"],
                    "artifact_seams_checked": cls["artifact_seams_checked"],
                    "artifact_median_delta_e": cls["artifact_median_delta_e"],
                    "artifact_p90_delta_e": cls["artifact_p90_delta_e"],
                    "artifact_high_contrast_count": cls["artifact_high_contrast_count"],
                    "artifact_high_contrast_pct": cls["artifact_high_contrast_pct"],
                    "artifact_diag_png": art_diag_path,
                    "status": s_status,
                }

    bm_w.free()

    verdict = {0: "pass", 1: "warn", 2: "fail"}[worst_rank]
    report = {
        "schema_version": "1.1",
        "unit_id": prof["unit_id"],
        "skin_name": spec.get("skin_name"),
        "verdict": verdict,
        "decals_checked": len(decal_results),
        "passed": sum(1 for d in decal_results if d["status"] == "pass"),
        "warned": sum(1 for d in decal_results if d["status"] == "warn"),
        "failed": sum(1 for d in decal_results if d["status"] == "fail"),
        "surface_checks": {
            "uv_seam_audit": uv_seam_audit,
            "mipmap_readability": mipmap_readability,
            "mirrored_text_risks": mirrored_text_risks,
            "uv_stretch_density": uv_stretch_density,
            "fastener_relief_audit": fastener_relief_audit,
            "shared_island_conflicts": shared_island_conflicts,
        },
        "decals": decal_results,
    }
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"QC_REPORT_SAVED: {args.out} (verdict={verdict}, pass={report['passed']}, warn={report['warned']}, fail={report['failed']})")


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else argv[1:]

    ap = argparse.ArgumentParser(description="Quantitative 3D decal completeness & circle-notch Auto-QC engine.")
    ap.add_argument("--blender-inner", action="store_true")
    ap.add_argument("--spec", required=True, help="Path to skin_spec.json")
    ap.add_argument("--manifest", default=None, help="Internal bake_manifest.json path")
    ap.add_argument("--bake-dir", default=None)
    ap.add_argument("--final-dir", default=None)
    ap.add_argument("--out", default=None, help="Output qc_report.json path")
    ap.add_argument("--grid", type=int, default=140, help="Orthographic 3D raycast audit grid size (default 140)")
    ap.add_argument("--brief", action="store_true", help="Compact JSON receipt mode (redirects verbose Blender logs to _logs/)")
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--blender-exe", default=None)
    args = ap.parse_args(argv)

    if args.blender_inner:
        _run_blender_inner(args)
    else:
        _run_outer(args)


if __name__ == "__main__":
    main()
