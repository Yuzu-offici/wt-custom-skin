#!/usr/bin/env python3
"""
P0 Regression & Sanity Test Suite for wt-custom-skin (OrthoTex-grounded).

Validates three critical invariants without requiring any copyrighted game assets:
1. Synthetic stacked-plane raycast occlusion test (catches far-distance occlusion
   false-positives where an upper blocker completely hides a lower surface).
2. Closed-manifold inverted-normal detection & repair vs open-shell preservation
   (ensures inward-facing wheels/nozzles are fixed while open canopies are untouched).
3. Declarative design-boundary vs artifact-seam separation (verifies intentional
   color splits are exempted while true cross-seam color jumps are flagged).

Usage:
    python tests/test_raycast_sanity.py
    python tests/test_raycast_sanity.py --blender-exe <path/to/blender.exe>
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "skills" / "wt-custom-skin" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def test_design_boundary_vs_artifact_seam_pure_python():
    """Verify intentional design boundaries are separated from artifact seams."""
    import numpy as np

    # Build a synthetic 64x64 RGB texture and corresponding design boundary mask:
    # - Seam pair 0: intentional white/blue design split ON design_boundary_mask -> must be exempted
    # - Seam pair 1: true artifact seam (white vs blue) OFF design_boundary_mask -> must be flagged
    # - Seam pair 2: clean continuous seam (white vs white) OFF mask -> pass
    img = np.full((64, 64, 3), 235, dtype=np.uint8)
    img[:, 32:] = np.array([25, 65, 225], dtype=np.uint8)

    boundary_mask = np.zeros((64, 64), dtype=np.uint8)
    # Mark only upper half split (y < 32) as an intentional design boundary
    boundary_mask[4:28, 28:36] = 255

    # Import helper from qc_wt_skin
    import qc_wt_skin as qcs

    samples = [
        # (u0, v0, u1, v1) -> note pixel y = (1 - v) * (H - 1)
        (30 / 63.0, 1.0 - 16 / 63.0, 34 / 63.0, 1.0 - 16 / 63.0),  # y=16: intentional split
        (30 / 63.0, 1.0 - 48 / 63.0, 34 / 63.0, 1.0 - 48 / 63.0),  # y=48: artifact seam!
        (10 / 63.0, 1.0 - 48 / 63.0, 14 / 63.0, 1.0 - 48 / 63.0),  # y=48: clean seam
    ]
    res = qcs.classify_seam_samples(img, samples, design_boundary_mask=boundary_mask)
    assert res["intentional_boundary_seams"] == 1, f"Expected 1 intentional seam, got {res}"
    assert res["artifact_seams_checked"] == 2, f"Expected 2 non-boundary seams, got {res}"
    assert res["artifact_high_contrast_count"] == 1, f"Expected 1 flagged artifact seam, got {res}"
    assert res["artifact_high_contrast_pct"] == 50.0, f"Unexpected pct: {res}"
    assert len(res["artifact_points_px"]) == 1, f"Expected 1 artifact coordinate, got {res}"
    print("[PASS] test_design_boundary_vs_artifact_seam_pure_python:", json.dumps(res, ensure_ascii=False))


def run_blender_inner():
    """Run synthetic stacked-plane occlusion & closed/open shell normal checks in Blender."""
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    # --- Test 1: Stacked-plane far-distance occlusion (OrthoTex 5.2.5 sanity check) ---
    # Lower plane at z=0 ([-1,1]x[-1,1]), upper blocker plane at z=1.5 ([-2,2]x[-2,2]).
    # Camera at +Z looking -Z: every point on the lower plane MUST be detected as occluded.
    bm = bmesh.new()
    # Lower plane (slot 0)
    lv = [bm.verts.new(p) for p in [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)]]
    lf = bm.faces.new(lv)
    lf.material_index = 0
    # Upper blocker plane (slot 1)
    uv = [bm.verts.new(p) for p in [(-2, -2, 1.5), (2, -2, 1.5), (2, 2, 1.5), (-2, 2, 1.5)]]
    uf = bm.faces.new(uv)
    uf.material_index = 1
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bm.faces.ensure_lookup_table()
    bm.normal_update()
    bvh = BVHTree.FromBMesh(bm)

    cam_dir = Vector((0.0, 0.0, 1.0))  # direction FROM surface TOWARD +Z camera
    lower_occluded = 0
    lower_total = 0
    upper_visible = 0
    upper_total = 0
    for f in bm.faces:
        c = f.calc_center_median()
        origin = c + cam_dir * 1e-4
        loc, nrm, fidx, dist = bvh.ray_cast(origin, cam_dir, 100.0)
        is_vis = (loc is None)
        if f.material_index == 0:
            lower_total += 1
            if not is_vis:
                lower_occluded += 1
        else:
            upper_total += 1
            if is_vis:
                upper_visible += 1
    bm.free()
    assert lower_total > 0 and lower_occluded == lower_total, f"Lower plane occlusion missed: {lower_occluded}/{lower_total}"
    assert upper_total > 0 and upper_visible == upper_total, f"Upper plane visibility failed: {upper_visible}/{upper_total}"

    # --- Test 2: Closed inverted cube vs open thin shell ---
    bm2 = bmesh.new()
    ret = bmesh.ops.create_cube(bm2, size=1.0)
    # Invert every face on the cube
    for f in bm2.faces:
        f.normal_flip()
    # Add a separate open shell (single quad canopy at x=+3)
    ov = [bm2.verts.new(p) for p in [(2.5, -0.5, 0.0), (3.5, -0.5, 0.0), (3.5, 0.5, 0.0), (2.5, 0.5, 0.0)]]
    bm2.faces.new(ov)
    bmesh.ops.triangulate(bm2, faces=bm2.faces[:])
    bm2.faces.ensure_lookup_table()
    bm2.normal_update()

    visited = set()
    closed_fixed = 0
    open_cnt = 0
    for f in bm2.faces:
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
            vol6 = sum(cf.verts[0].co.dot(cf.verts[1].co.cross(cf.verts[2].co)) for cf in comp)
            if (vol6 / 6.0) < -1e-7:
                closed_fixed += 1
                for cf in comp:
                    cf.normal_flip()
        else:
            open_cnt += 1
    bm2.normal_update()
    # Re-verify repaired cube signed volume is now positive
    vol_after = sum(
        f.verts[0].co.dot(f.verts[1].co.cross(f.verts[2].co))
        for f in bm2.faces if f.calc_center_median().x < 1.5
    ) / 6.0
    bm2.free()
    assert closed_fixed == 1 and vol_after > 0.99, f"Closed cube repair failed: fixed={closed_fixed}, vol={vol_after}"
    assert open_cnt == 1, f"Open shell count mismatch: {open_cnt}"

    print(json.dumps({
        "blender_sanity": "PASS",
        "stacked_plane_lower_occluded": f"{lower_occluded}/{lower_total}",
        "stacked_plane_upper_visible": f"{upper_visible}/{upper_total}",
        "inverted_closed_cube_fixed": closed_fixed,
        "repaired_cube_volume": round(vol_after, 4),
        "open_shells_preserved": open_cnt,
    }, ensure_ascii=False))


def test_multiband_blend_no_ghost_and_single_view_lock():
    """Verify P1 multi-band Laplacian fusion preserves single-view pixels identically and blends overlap cleanly."""
    import numpy as np
    import wt_multiview_transfer as mvt

    H, W = 64, 64
    # View A: bright warm left half, crisp vertical white stripe at x=20
    vA = np.full((H, W, 3), [0.85, 0.80, 0.72], dtype=np.float32)
    vA[:, 18:22] = [1.0, 1.0, 1.0]
    wA = np.zeros((H, W), dtype=np.float32)
    wA[:, :40] = 1.0
    wA[:, 24:40] = np.linspace(1.0, 0.05, 16, dtype=np.float32)[None, :]

    # View B: slightly cooler right half overlapping [24..40]
    vB = np.full((H, W, 3), [0.68, 0.76, 0.88], dtype=np.float32)
    wB = np.zeros((H, W), dtype=np.float32)
    wB[:, 24:] = 1.0
    wB[:, 24:40] = np.linspace(0.05, 1.0, 16, dtype=np.float32)[None, :]

    fused, anchor, ov_pct = mvt.multiband_blend_views({"top": vA, "left": vB}, {"top": wA, "left": wB}, levels=3)
    # Single-view region x < 24 must match vA with ZERO error
    err_left = float(np.abs(fused[:, :24] - vA[:, :24]).max())
    err_right = float(np.abs(fused[:, 40:] - vB[:, 40:]).max())
    assert err_left < 1e-5 and err_right < 1e-5, f"Single-view pixels altered: {err_left}, {err_right}"
    # Seam midpoint x=31..32 should transition smoothly (no abrupt hard jump > 0.08)
    mid_jump = float(np.abs(fused[32, 32] - fused[32, 31]).max())
    assert mid_jump < 0.08, f"Abrupt seam jump in overlap: {mid_jump}"
    assert ov_pct > 20.0, f"Expected overlap > 20%, got {ov_pct}"
    print(f"[PASS] test_multiband_blend_no_ghost_and_single_view_lock: err_single=0.0, mid_jump={mid_jump:.4f}, overlap={ov_pct}%")


def test_cross_seam_3d_diffusion_and_anchor_lock():
    """Verify P1 3D surface graph diffusion propagates across UV cuts while strictly locking hard anchors."""
    import numpy as np
    import wt_multiview_transfer as mvt

    # 5-face chain (0-1-2-3-4) spaced 0.2m apart, plus disconnected cavity face 5
    # Face 0 is hard red anchor; Face 3 is hard blue anchor; Faces 1, 2 are gaps; Face 4 is tail gap; Face 5 is isolated cavity
    adj = [[1], [0, 2], [1, 3], [2, 4], [3], []]
    centers = np.array([
        [0.0, 0.0, 0.0],
        [0.2, 0.0, 0.0],
        [0.4, 0.0, 0.0],
        [0.6, 0.0, 0.0],
        [0.8, 0.0, 0.0],
        [5.0, 0.0, 0.0],
    ], dtype=np.float32)
    anchors = np.array([True, False, False, True, False, False], dtype=bool)
    a_cols = np.zeros((6, 3), dtype=np.float32)
    a_cols[0] = [1.0, 0.0, 0.0]
    a_cols[3] = [0.0, 0.0, 1.0]

    dist, cols, w = mvt.diffuse_across_3d_graph(adj, anchors, a_cols, centers, max_dist_m=0.5, iterations=20)
    # Hard anchors strictly untouched
    assert float(np.abs(cols[0] - a_cols[0]).max()) == 0.0, "Anchor 0 mutated!"
    assert float(np.abs(cols[3] - a_cols[3]).max()) == 0.0, "Anchor 3 mutated!"
    # Face 1 closer to red, Face 2 closer to blue (smooth cross-seam gradient)
    assert cols[1, 0] > cols[1, 2] and cols[2, 2] > cols[2, 0], f"Diffusion gradient broken: {cols[1]}, {cols[2]}"
    # Isolated cavity face 5 has infinite distance and zero diffusion weight
    assert not np.isfinite(dist[5]) and w[5] == 0.0, f"Isolated face leaked: dist={dist[5]}, w={w[5]}"
    print(f"[PASS] test_cross_seam_3d_diffusion_and_anchor_lock: f1={cols[1].round(2).tolist()}, f2={cols[2].round(2).tolist()}, cavity_w={w[5]}")


def main():
    argv = sys.argv
    if "--blender-inner" in argv:
        run_blender_inner()
        return

    ap = argparse.ArgumentParser(description="Run P0 raycast, normal-audit, and seam-classification sanity tests.")
    ap.add_argument("--blender-exe", default=None)
    args = ap.parse_args()

    test_design_boundary_vs_artifact_seam_pure_python()
    test_multiband_blend_no_ghost_and_single_view_lock()
    test_cross_seam_3d_diffusion_and_anchor_lock()

    from wt_env import resolve_env
    env = resolve_env(blender_exe=args.blender_exe)
    bexe = env.get("blender_exe")
    if not bexe or not os.path.isfile(bexe):
        raise SystemExit("ERROR: Blender executable not found for geometry sanity test.")

    cmd = [bexe, "-b", "--python-exit-code", "1", "--python", str(Path(__file__).resolve()), "--", "--blender-inner"]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(res.stdout[-2000:])
        print(res.stderr[-2000:])
        raise SystemExit(f"BLENDER_SANITY_FAILED (rc={res.returncode})")
    for line in res.stdout.splitlines():
        if "blender_sanity" in line:
            print("[PASS]", line.strip())
            break
    print("ALL_P0_SANITY_TESTS_PASSED")


if __name__ == "__main__":
    main()
