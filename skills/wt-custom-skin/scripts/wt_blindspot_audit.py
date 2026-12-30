#!/usr/bin/env python3
"""
P0-3: 4-Tier Uncovered Blindspot Classifier & Player Visual Saliency Heatmap
(Clean-Room Apache-2.0 implementation grounded in OrthoTex exp04 / exp08 & Section 3.5).

Classifies every primary-surface triangle of a War Thunder ground or air vehicle under
a chosen set of orthographic design views (default: air='top,left', ground='top,left,rear')
using outward-to-camera BVHTree raycasts (zero far-occlusion false positives) into:
  - covered                  (green  #2B8A3E): directly visible in at least one design view
  - tier0_occluded           (slate  #3A4252): permanently occluded / interior cavities
  - tier1_symmetry_solvable  (cyan   #22B8CF): uncovered but solvable via Y=0 L/R mirror
  - tier2_rare_angle         (amber  #F5A623): visible only from low-saliency / rare angles
  - tier3_high_saliency_gap  (red    #F03E3E): high-saliency player-visible gap needing polish

Outputs:
  - blindspot_report.json
  - blindspot_4tier_<role>.png    (Arachne-ready color-coded UV overlay mask)
  - saliency_heatmap_<role>.png   (3rd-person player visual saliency heatmap in UV space)

Usage:
    python wt_blindspot_audit.py --profile <vehicle_profile.json> [--views top,left] [--res 1024] [--out-dir <dir>]
"""

import argparse
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


VIEW_DIRS = {
    "top":    (0.0, 0.0, 1.0),
    "bottom": (0.0, 0.0, -1.0),
    "left":   (0.0, 1.0, 0.0),
    "right":  (0.0, -1.0, 0.0),
    "front":  (1.0, 0.0, 0.0),
    "rear":   (-1.0, 0.0, 0.0),
}

# Color palette (R, G, B) for 4-tier blindspot UV map
TIER_COLORS = {
    0: (43, 138, 62),    # covered
    1: (58, 66, 82),     # tier0_occluded (true invisible)
    2: (34, 184, 207),   # tier1_symmetry_solvable
    3: (245, 166, 35),   # tier2_rare_angle
    4: (240, 62, 62),    # tier3_high_saliency_gap
}


def _player_saliency_cameras(vehicle_type: str):
    """Return list of ((vx, vy, vz), weight) camera directions representing WT 3rd-person view."""
    cams = []
    if vehicle_type == "air":
        # Air combat 3rd-person: dorsal wings, spine, rear-top chase, vertical tail sides
        raw = [
            ((-0.55,  0.00,  0.83), 1.00),  # chase rear-top (most frequent)
            ((-0.45,  0.45,  0.77), 0.90),  # chase rear-left-top
            ((-0.45, -0.45,  0.77), 0.90),  # chase rear-right-top
            (( 0.00,  0.00,  1.00), 0.85),  # pure dorsal planform
            (( 0.25,  0.70,  0.66), 0.70),  # hangar front-left 3/4
            (( 0.25, -0.70,  0.66), 0.70),  # hangar front-right 3/4
            (( 0.00,  0.92,  0.38), 0.65),  # left side + vertical tail
            (( 0.00, -0.92,  0.38), 0.65),  # right side + vertical tail
            (( 0.75,  0.35,  0.56), 0.50),  # front-left upper
            (( 0.75, -0.35,  0.56), 0.50),  # front-right upper
            ((-0.30,  0.60, -0.74), 0.15),  # rare belly left
            ((-0.30, -0.60, -0.74), 0.15),  # rare belly right
        ]
    else:
        # Ground combat 3rd-person: rear engine deck, turret rear/top, upper front plate, sides
        raw = [
            ((-0.72,  0.00,  0.69), 1.00),  # chase rear-top (engine deck + turret rear)
            ((-0.55,  0.55,  0.63), 0.90),  # rear-left 3/4
            ((-0.55, -0.55,  0.63), 0.90),  # rear-right 3/4
            (( 0.00,  0.00,  1.00), 0.80),  # turret roof / top deck
            (( 0.65,  0.45,  0.61), 0.75),  # hangar front-left 3/4 (UFP)
            (( 0.65, -0.45,  0.61), 0.75),  # hangar front-right 3/4
            (( 0.00,  0.90,  0.44), 0.65),  # left flank
            (( 0.00, -0.90,  0.44), 0.65),  # right flank
            (( 0.88,  0.00,  0.47), 0.60),  # direct front glacis
            ((-0.90,  0.00,  0.44), 0.60),  # direct rear hull
            (( 0.35,  0.65, -0.67), 0.05),  # underbelly (rare)
            ((-0.35, -0.65, -0.67), 0.05),  # underbelly (rare)
        ]
    for (x, y, z), w in raw:
        n = math.sqrt(x * x + y * y + z * z)
        cams.append(((x / n, y / n, z / n), w))
    return cams


def _sphere_probe_dirs():
    """26-direction full-sphere probe set to distinguish true interior cavities from exterior faces."""
    dirs = []
    for dx in (-1.0, 0.0, 1.0):
        for dy in (-1.0, 0.0, 1.0):
            for dz in (-1.0, 0.0, 1.0):
                if dx == 0.0 and dy == 0.0 and dz == 0.0:
                    continue
                n = math.sqrt(dx * dx + dy * dy + dz * dz)
                dirs.append((dx / n, dy / n, dz / n))
    return dirs


def _heatmap_rgb(v: float):
    """Map saliency score v in [0, 1] -> dark-blue -> cyan -> yellow -> bright-red."""
    v = max(0.0, min(1.0, float(v)))
    if v < 0.25:
        t = v / 0.25
        return (int(18 + 16 * t), int(28 + 90 * t), int(64 + 146 * t))
    elif v < 0.55:
        t = (v - 0.25) / 0.30
        return (int(34 + 206 * t), int(118 + 92 * t), int(210 - 155 * t))
    else:
        t = (v - 0.55) / 0.45
        return (int(240 + 15 * t), int(210 - 165 * t), int(55 - 25 * t))


def _rasterize_uv_triangles(uv_tris, vals, res, bg_rgb=(20, 24, 34), mode="tier"):
    """Fast PIL-based UV triangle rasterizer (mode='tier' or 'saliency')."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (res, res), bg_rgb)
    dr = ImageDraw.Draw(im)

    # Sort so higher-priority tiers paint on top when UV islands overlap slightly
    order = sorted(range(len(uv_tris)), key=lambda i: vals[i])
    for idx in order:
        (u0, v0), (u1, v1), (u2, v2) = uv_tris[idx]
        p0 = (int(round(u0 * (res - 1))), int(round((1.0 - v0) * (res - 1))))
        p1 = (int(round(u1 * (res - 1))), int(round((1.0 - v1) * (res - 1))))
        p2 = (int(round(u2 * (res - 1))), int(round((1.0 - v2) * (res - 1))))
        col = TIER_COLORS[int(vals[idx])] if mode == "tier" else _heatmap_rgb(vals[idx])
        dr.polygon([p0, p1, p2], fill=col)
    return im


def run_blender_inner(args):
    import bpy
    import bmesh
    import numpy as np
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    prof = json.loads(Path(args.profile).read_text(encoding="utf-8-sig"))
    vtype = prof.get("vehicle_type", "ground")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    res = int(args.res)

    if args.views:
        view_names = [v.strip().lower() for v in args.views.split(",") if v.strip().lower() in VIEW_DIRS]
    else:
        view_names = ["top", "left"] if vtype == "air" else ["top", "left", "rear"]
    if not view_names:
        view_names = ["top", "left"]

    bpy.ops.wm.open_mainfile(filepath=prof["base_blend"])
    main_obj = bpy.data.objects.get(prof["mesh_name"]) or next(o for o in bpy.data.objects if o.type == 'MESH')
    mw = main_obj.matrix_world

    # Strip non-paintable FX / transparent cutout slots before BVH build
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

    # Repair inward-facing closed manifolds via welded topology copy (handles glTF split UV vertices)
    orig_lay = bm_w.faces.layers.int.new("_orig_fi")
    for idx_f, f in enumerate(bm_w.faces):
        f[orig_lay] = idx_f
    bm_topo = bm_w.copy()
    bmesh.ops.remove_doubles(bm_topo, verts=bm_topo.verts[:], dist=0.0005)
    bm_topo.faces.ensure_lookup_table()
    topo_orig_lay = bm_topo.faces.layers.int.get("_orig_fi")

    visited = set()
    closed_shells = 0
    inv_fixed = 0
    open_shells = 0
    flip_orig_indices = []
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
            closed_shells += 1
            vol6 = sum(cf.verts[0].co.dot(cf.verts[1].co.cross(cf.verts[2].co)) for cf in comp if len(cf.verts) >= 3)
            if (vol6 / 6.0) < -1e-7:
                inv_fixed += 1
                if topo_orig_lay is not None:
                    for cf in comp:
                        flip_orig_indices.append(int(cf[topo_orig_lay]))
        else:
            open_shells += 1
    bm_topo.free()
    for oidx in flip_orig_indices:
        if 0 <= oidx < len(bm_w.faces):
            bm_w.faces[oidx].normal_flip()
    bm_w.faces.layers.int.remove(orig_lay)

    bm_w.normal_update()
    uv_lay = bm_w.loops.layers.uv.active
    bvh = BVHTree.FromBMesh(bm_w)

    mn = Vector(prof["bbox"]["min"])
    mx = Vector(prof["bbox"]["max"])
    diag = (mx - mn).length + 5.0

    pg = prof.get("primary_groups") or {}
    role_slots = {}
    for role in ("body", "turret"):
        sl = pg.get(role, {}).get("slots") or []
        if sl:
            role_slots[role] = set(int(x) for x in sl)

    design_vecs = [Vector(VIEW_DIRS[vn]).normalized() for vn in view_names]
    sal_cams = [(Vector(d).normalized(), w) for d, w in _player_saliency_cameras(vtype)]
    sal_w_sum = sum(w for _, w in sal_cams)
    probe_vecs = [Vector(d).normalized() for d in _sphere_probe_dirs()]

    eps = max(5e-4, diag * 4e-5)

    def _is_visible_from(pt, nrm, cam_dir, min_dot=0.12):
        if nrm.dot(cam_dir) < min_dot:
            return False
        loc, _, _, _ = bvh.ray_cast(pt + cam_dir * eps, cam_dir, diag)
        return loc is None

    role_reports = {}
    for role, tset in role_slots.items():
        faces = [f for f in bm_w.faces if f.material_index in tset and f.calc_area() > 1e-9]
        if not faces:
            continue

        # 1. Design view coverage check + spatial hash for Y=0 symmetry lookup
        # Symmetry lookup grid quantized to 6cm cells over covered faces
        sym_q = 16.0  # ~6.25 cm cell
        covered_sym_cells = set()
        face_meta = []  # (face, center, normal, area, covered_bool)

        for f in faces:
            c = f.calc_center_median()
            n = f.normal
            a = float(f.calc_area())
            cov = False
            for dv in design_vecs:
                if _is_visible_from(c, n, dv, min_dot=0.12):
                    cov = True
                    break
            if cov:
                key = (int(round(c.x * sym_q)), int(round(c.y * sym_q)), int(round(c.z * sym_q)))
                covered_sym_cells.add(key)
            face_meta.append((f, c, n, a, cov))

        # 2. Classify uncovered faces into 4 tiers + compute player saliency for ALL faces
        tier_areas = {0: 0.0, 1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0}
        tier_counts = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0}
        uv_tris = []
        tier_vals = []
        sal_vals = []

        for f, c, n, a, cov in face_meta:
            # Player visual saliency score
            s_acc = 0.0
            for cdir, cw in sal_cams:
                nd = n.dot(cdir)
                if nd > 0.12:
                    loc, _, _, _ = bvh.ray_cast(c + cdir * eps, cdir, diag)
                    if loc is None:
                        s_acc += cw * nd
            sal = min(1.0, s_acc / (sal_w_sum * 0.35))

            if cov:
                tier = 0  # covered
            else:
                # Check Y=0 symmetry solvability (only if away from centerline > 5cm)
                sym_ok = False
                if abs(c.y) > 0.05:
                    mx_k = int(round(c.x * sym_q))
                    my_k = int(round(-c.y * sym_q))
                    mz_k = int(round(c.z * sym_q))
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            for dz in (-1, 0, 1):
                                if (mx_k + dx, my_k + dy, mz_k + dz) in covered_sym_cells:
                                    sym_ok = True
                                    break
                            if sym_ok:
                                break
                        if sym_ok:
                            break

                if sym_ok:
                    tier = 2  # tier1_symmetry_solvable
                elif sal >= 0.25:
                    tier = 4  # tier3_high_saliency_gap
                else:
                    # Distinguish true occluded cavity vs rare-angle exterior
                    any_ext = False
                    if sal > 0.01:
                        any_ext = True
                    else:
                        for pv in probe_vecs:
                            if _is_visible_from(c, n, pv, min_dot=0.10):
                                any_ext = True
                                break
                    tier = 3 if any_ext else 1  # 3=rare_angle, 1=occluded

            tier_areas[tier] += a
            tier_counts[tier] += 1

            if uv_lay is not None and len(f.loops) >= 3:
                u0, v0 = f.loops[0][uv_lay].uv.x % 1.0, f.loops[0][uv_lay].uv.y % 1.0
                u1, v1 = f.loops[1][uv_lay].uv.x % 1.0, f.loops[1][uv_lay].uv.y % 1.0
                u2, v2 = f.loops[2][uv_lay].uv.x % 1.0, f.loops[2][uv_lay].uv.y % 1.0
                uv_tris.append(((u0, v0), (u1, v1), (u2, v2)))
                tier_vals.append(tier)
                sal_vals.append(sal)

        total_area = max(1e-9, sum(tier_areas.values()))
        uncov_area = max(1e-9, total_area - tier_areas[0])

        tier_png = out_dir / f"blindspot_4tier_{role}.png"
        sal_png = out_dir / f"saliency_heatmap_{role}.png"
        if uv_tris:
            _rasterize_uv_triangles(uv_tris, tier_vals, res, mode="tier").save(str(tier_png))
            _rasterize_uv_triangles(uv_tris, sal_vals, res, mode="saliency").save(str(sal_png))

        role_reports[role] = {
            "faces_total": len(faces),
            "area_m2_total": round(total_area, 3),
            "covered_pct": round(tier_areas[0] * 100.0 / total_area, 2),
            "uncovered_pct": round((total_area - tier_areas[0]) * 100.0 / total_area, 2),
            "tiers_of_total_pct": {
                "covered": round(tier_areas[0] * 100.0 / total_area, 2),
                "tier0_occluded": round(tier_areas[1] * 100.0 / total_area, 2),
                "tier1_symmetry_solvable": round(tier_areas[2] * 100.0 / total_area, 2),
                "tier2_rare_angle": round(tier_areas[3] * 100.0 / total_area, 2),
                "tier3_high_saliency_gap": round(tier_areas[4] * 100.0 / total_area, 2),
            },
            "tiers_of_uncovered_pct": {
                "tier0_occluded": round(tier_areas[1] * 100.0 / uncov_area, 2),
                "tier1_symmetry_solvable": round(tier_areas[2] * 100.0 / uncov_area, 2),
                "tier2_rare_angle": round(tier_areas[3] * 100.0 / uncov_area, 2),
                "tier3_high_saliency_gap": round(tier_areas[4] * 100.0 / uncov_area, 2),
            },
            "face_counts": {
                "covered": tier_counts[0],
                "tier0_occluded": tier_counts[1],
                "tier1_symmetry_solvable": tier_counts[2],
                "tier2_rare_angle": tier_counts[3],
                "tier3_high_saliency_gap": tier_counts[4],
            },
            "blindspot_4tier_png": str(tier_png) if uv_tris else None,
            "saliency_heatmap_png": str(sal_png) if uv_tris else None,
        }

    bm_w.free()

    report = {
        "schema_version": "1.0",
        "unit_id": prof["unit_id"],
        "vehicle_type": vtype,
        "design_views": view_names,
        "mesh_sanitization": {
            "stripped_fx_faces": stripped_fx,
            "closed_shells": closed_shells,
            "inverted_closed_shells_fixed": inv_fixed,
            "open_shells": open_shells,
        },
        "roles": role_reports,
    }
    rep_path = out_dir / "blindspot_report.json"
    rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"BLINDSPOT_AUDIT_SAVED: {rep_path}")
    for r, rr in role_reports.items():
        tu = rr["tiers_of_uncovered_pct"]
        tt = rr["tiers_of_total_pct"]
        print(
            f"  [{r}] covered={rr['covered_pct']}% | uncovered={rr['uncovered_pct']}% | "
            f"high_saliency_gap={tt['tier3_high_saliency_gap']}% total ({tu['tier3_high_saliency_gap']}% of uncov) | "
            f"sym={tu['tier1_symmetry_solvable']}% | rare={tu['tier2_rare_angle']}% | occluded={tu['tier0_occluded']}%"
        )


def main():
    argv = sys.argv
    if "--blender-inner" in argv:
        idx = argv.index("--") + 1 if "--" in argv else 1
        ap = argparse.ArgumentParser()
        ap.add_argument("--blender-inner", action="store_true")
        ap.add_argument("--profile", required=True)
        ap.add_argument("--views", default=None)
        ap.add_argument("--res", type=int, default=1024)
        ap.add_argument("--out-dir", required=True)
        run_blender_inner(ap.parse_args(argv[idx:]))
        return

    ap = argparse.ArgumentParser(description="4-Tier Uncovered Blindspot Classifier & Player Visual Saliency Heatmap.")
    ap.add_argument("--profile", required=True, help="Path to vehicle_profile.json")
    ap.add_argument("--views", default=None, help="Comma-separated design views (default: air='top,left', ground='top,left,rear')")
    ap.add_argument("--res", type=int, default=1024, help="Output UV map resolution (default: 1024)")
    ap.add_argument("--out-dir", default=None, help="Output directory (defaults to <bake_dir>/_blindspot)")
    ap.add_argument("--blender-exe", default=None)
    args = ap.parse_args()

    from wt_env import resolve_env
    env = resolve_env(blender_exe=args.blender_exe)
    bexe = env.get("blender_exe")
    if not bexe or not os.path.isfile(bexe):
        raise SystemExit("ERROR: Blender executable not found.")

    prof = json.loads(Path(args.profile).read_text(encoding="utf-8-sig"))
    out_dir = Path(args.out_dir) if args.out_dir else (Path(prof["bake_dir"]) / "_blindspot")
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        bexe, "-b", "--python-exit-code", "1", "--python", str(Path(__file__).resolve()), "--",
        "--blender-inner",
        "--profile", str(Path(args.profile).resolve()),
        "--res", str(args.res),
        "--out-dir", str(out_dir.resolve()),
    ]
    if args.views:
        cmd.extend(["--views", args.views])
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(res.stdout[-2000:])
        print(res.stderr[-2000:])
        raise SystemExit(f"BLINDSPOT_AUDIT_FAILED (rc={res.returncode})")
    for line in res.stdout.splitlines():
        if line.startswith("BLINDSPOT_AUDIT_SAVED:") or line.startswith("  ["):
            print(line)


if __name__ == "__main__":
    main()
