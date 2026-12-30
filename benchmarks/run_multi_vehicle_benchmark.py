#!/usr/bin/env python3
"""
P2-2: Multi-Vehicle Cross-Category Quantitative Benchmark Suite for wt-custom-skin.

Addresses the single-model limitation noted in OrthoTex Section 6 (F-16XL only) by running
reproducible geometry, normal-health, 4-tier uncovered blindspot, saliency, and (when skins
exist) declarative artifact-seam & Mip-3 readability audits across multiple real War Thunder
air and ground vehicles.

Outputs:
  - benchmark_summary.json  (machine-readable per-vehicle & category-aggregate metrics)
  - benchmark_report.md     (Markdown comparison table ready for docs / papers)

Usage:
    python benchmarks/run_multi_vehicle_benchmark.py --units j_16,su_25tm,mirage_2000_5ei,cn_ztz_96b,us_m1a1_hc_usmc_sm,t_80ud
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "skills" / "wt-custom-skin" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _find_latest_qc_for_unit(final_root: Path, unit_id: str):
    if not final_root.is_dir():
        return None
    best = None
    best_mtime = -1.0
    for qc in final_root.glob("*/qc_report.json"):
        try:
            j = json.loads(qc.read_text(encoding="utf-8"))
            if str(j.get("unit_id") or "").lower() == unit_id.lower():
                mt = qc.stat().st_mtime
                if mt > best_mtime:
                    best_mtime = mt
                    best = j
        except Exception:
            continue
    return best


def main():
    ap = argparse.ArgumentParser(description="Multi-vehicle cross-category quantitative benchmark suite.")
    ap.add_argument("--models-root", default=None, help="Directory containing <unit>/vehicle_profile.json (default: <work_dir>/models)")
    ap.add_argument("--final-root", default=None, help="Directory containing <skin>/qc_report.json (default: <work_dir>/final_png)")
    ap.add_argument("--units", default=None, help="Optional comma-separated unit_ids to benchmark (default: all valid profiles)")
    ap.add_argument("--res", type=int, default=512, help="UV audit raster resolution (default: 512 for fast multi-model sweeps)")
    ap.add_argument("--out-dir", default=None, help="Output directory for benchmark_summary.json & benchmark_report.md")
    ap.add_argument("--blender-exe", default=None)
    args = ap.parse_args()

    from wt_env import resolve_env
    env = resolve_env(blender_exe=args.blender_exe)
    work_dir = Path(env["work_dir"])
    models_root = Path(args.models_root) if args.models_root else (work_dir / "models")
    final_root = Path(args.final_root) if args.final_root else (work_dir / "final_png")
    out_dir = Path(args.out_dir) if args.out_dir else (work_dir / "benchmarks" / "multi_vehicle_p2")
    out_dir.mkdir(parents=True, exist_ok=True)

    wanted = None
    if args.units:
        wanted = {u.strip().lower() for u in args.units.split(",") if u.strip()}

    profiles = []
    for vp in sorted(models_root.glob("*/vehicle_profile.json")):
        try:
            j = json.loads(vp.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        uid = str(j.get("unit_id") or vp.parent.name)
        if wanted and uid.lower() not in wanted:
            continue
        if not Path(j.get("base_blend") or "").is_file():
            continue
        profiles.append((uid, vp, j))

    if not profiles:
        raise SystemExit(f"ERROR: No valid vehicle_profile.json with base_blend found under {models_root}")

    audit_script = SCRIPTS_DIR / "wt_blindspot_audit.py"
    py_exe = env.get("blender_python") or sys.executable
    bexe = env.get("blender_exe")

    rows = []
    t_all = time.time()
    for uid, vp, pjson in profiles:
        t0 = time.time()
        vtype = pjson.get("vehicle_type", "ground")
        unit_out = out_dir / uid
        unit_out.mkdir(parents=True, exist_ok=True)
        cmd = [
            py_exe, str(audit_script),
            "--profile", str(vp),
            "--res", str(args.res),
            "--out-dir", str(unit_out),
        ]
        if bexe:
            cmd.extend(["--blender-exe", bexe])
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
        rep_p = unit_out / "blindspot_report.json"
        if proc.returncode != 0 or not rep_p.is_file():
            print(f"[SKIP/FAIL] {uid}: rc={proc.returncode}")
            continue

        brep = json.loads(rep_p.read_text(encoding="utf-8"))
        ms = brep.get("mesh_sanitization") or {}
        # Aggregate area across primary roles (body + turret on ground; body on air)
        roles = brep.get("roles") or {}
        tot_area = sum(float(r.get("area_m2_total", 0.0)) for r in roles.values())
        if tot_area <= 1e-6:
            continue

        def _w_avg(key_path):
            acc = 0.0
            for r in roles.values():
                a = float(r.get("area_m2_total", 0.0))
                val = r
                for k in key_path:
                    val = (val or {}).get(k)
                acc += float(val or 0.0) * a
            return round(acc / tot_area, 2)

        cov_pct = _w_avg(["covered_pct"])
        uncov_pct = round(100.0 - cov_pct, 2)
        t0_tot = _w_avg(["tiers_of_total_pct", "tier0_occluded"])
        t1_tot = _w_avg(["tiers_of_total_pct", "tier1_symmetry_solvable"])
        t2_tot = _w_avg(["tiers_of_total_pct", "tier2_rare_angle"])
        t3_tot = _w_avg(["tiers_of_total_pct", "tier3_high_saliency_gap"])
        t3_of_uncov = round(t3_tot * 100.0 / max(1e-6, uncov_pct), 2)

        # Pull optional skin QC metrics if this unit has a composed skin
        qc_j = _find_latest_qc_for_unit(final_root, uid)
        seam_art_p90 = None
        seam_exempt = None
        mip_ret = None
        if qc_j:
            sc = qc_j.get("surface_checks") or {}
            b_seam = (sc.get("uv_seam_audit") or {}).get("body") or {}
            seam_art_p90 = b_seam.get("artifact_p90_delta_e", b_seam.get("p90_delta_e"))
            seam_exempt = b_seam.get("intentional_boundary_seams")
            b_mip = (sc.get("mipmap_readability") or {}).get("body") or {}
            mip_ret = b_mip.get("contrast_retention_pct")

        elapsed = round(time.time() - t0, 1)
        row = {
            "unit_id": uid,
            "vehicle_type": vtype,
            "polys": int(pjson.get("polys", 0)),
            "design_views": brep.get("design_views"),
            "stripped_fx_faces": int(ms.get("stripped_fx_faces", 0)),
            "closed_shells": int(ms.get("closed_shells", 0)),
            "inverted_closed_shells_fixed": int(ms.get("inverted_closed_shells_fixed", 0)),
            "open_shells": int(ms.get("open_shells", 0)),
            "covered_pct": cov_pct,
            "uncovered_pct": uncov_pct,
            "tier0_occluded_total_pct": t0_tot,
            "tier1_symmetry_total_pct": t1_tot,
            "tier2_rare_angle_total_pct": t2_tot,
            "tier3_high_saliency_gap_total_pct": t3_tot,
            "tier3_high_saliency_gap_of_uncov_pct": t3_of_uncov,
            "artifact_seam_p90_de": seam_art_p90,
            "intentional_seams_exempt": seam_exempt,
            "mip3_retention_pct": mip_ret,
            "elapsed_s": elapsed,
        }
        rows.append(row)
        print(
            f"[BENCH] {uid:22s} ({vtype:6s}) | polys={row['polys']:7d} | fx={row['stripped_fx_faces']:4d} | "
            f"inv_fixed={row['inverted_closed_shells_fixed']:3d} | cov={cov_pct:5.2f}% | "
            f"high_sal_gap={t3_tot:4.2f}% ({t3_of_uncov:4.1f}% of uncov) | {elapsed}s"
        )

    # Category-level aggregates
    cat_agg = {}
    for vt in ("air", "ground"):
        sub = [r for r in rows if r["vehicle_type"] == vt]
        if not sub:
            continue
        n = len(sub)
        cat_agg[vt] = {
            "count": n,
            "avg_polys": int(round(sum(r["polys"] for r in sub) / n)),
            "avg_inverted_closed_shells_fixed": round(sum(r["inverted_closed_shells_fixed"] for r in sub) / n, 1),
            "avg_covered_pct": round(sum(r["covered_pct"] for r in sub) / n, 2),
            "avg_uncovered_pct": round(sum(r["uncovered_pct"] for r in sub) / n, 2),
            "avg_high_saliency_gap_total_pct": round(sum(r["tier3_high_saliency_gap_total_pct"] for r in sub) / n, 2),
            "avg_high_saliency_gap_of_uncov_pct": round(sum(r["tier3_high_saliency_gap_of_uncov_pct"] for r in sub) / n, 2),
        }

    summary = {
        "schema_version": "1.0",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "vehicles_benchmarked": len(rows),
        "total_elapsed_s": round(time.time() - t_all, 1),
        "category_aggregates": cat_agg,
        "vehicles": rows,
    }
    sum_p = out_dir / "benchmark_summary.json"
    sum_p.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # Emit Markdown benchmark report
    md = [
        "# `wt-custom-skin` 跨品类多载具量化基准报告（P2-2）",
        "",
        f"> 生成时间：{summary['timestamp']} ｜ 样本数：**{len(rows)} 辆真实战雷载具**（空战 + 陆战） ｜ 总耗时：{summary['total_elapsed_s']}s",
        "",
        "## 一、逐载具量化明细（几何健康 + 设计视图覆盖 + 四级盲区）",
        "",
        "| 载具 ID | 类型 | 三角面数 | 设计视图 | 剥离 FX 面 | 修复倒置壳体 | 直接覆盖 | 未覆盖 | 对称可解(全车) | 真不可见(全车) | **高显著性关键缺口(全车 / 占未覆盖)** |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in rows:
        vs = ",".join(r["design_views"] or [])
        md.append(
            f"| `{r['unit_id']}` | {r['vehicle_type']} | {r['polys']:,} | `{vs}` | {r['stripped_fx_faces']} | "
            f"**{r['inverted_closed_shells_fixed']}** | {r['covered_pct']}% | {r['uncovered_pct']}% | "
            f"{r['tier1_symmetry_total_pct']}% | {r['tier0_occluded_total_pct']}% | "
            f"**{r['tier3_high_saliency_gap_total_pct']}%** ({r['tier3_high_saliency_gap_of_uncov_pct']}%) |"
        )

    md.extend(["", "## 二、品类均值汇总（空战 vs 陆战）", ""])
    md.append("| 载具品类 | 样本数 | 平均面数 | 均值修复倒置壳体 | 均值直接覆盖 | 均值未覆盖 | **均值高显著性关键缺口(全车 / 占未覆盖)** |")
    md.append("| :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
    for vt, agg in cat_agg.items():
        md.append(
            f"| **{vt}** | {agg['count']} | {agg['avg_polys']:,} | {agg['avg_inverted_closed_shells_fixed']} | "
            f"{agg['avg_covered_pct']}% | {agg['avg_uncovered_pct']}% | "
            f"**{agg['avg_high_saliency_gap_total_pct']}%** ({agg['avg_high_saliency_gap_of_uncov_pct']}%) |"
        )

    rep_md = out_dir / "benchmark_report.md"
    rep_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"BENCHMARK_SUMMARY_SAVED: {sum_p}")
    print(f"BENCHMARK_REPORT_SAVED:  {rep_md}")


if __name__ == "__main__":
    main()
