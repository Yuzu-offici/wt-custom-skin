"""
Declarative Multi-Zone PBR Compositor, 6-View Previewer & DX9 Deployer (compose_wt_skin.py).

Reads `skin_spec.json` + `bake_manifest.json` produced by `bake_wt_skin.py`, enforces:
  - Automatic UV-conflict isolation (`body_uv_conflict.png` / `turret_uv_conflict.png`)
  - Left/right mirror UV isolation, wheel/tire protection, and aircraft mechanical bay protection
  - Cycles 3D AO + micro-rivets (or pure-normal aircraft panel lines) + bevel edge highlights
  - Strict Preview-Before-Deploy hygiene: writes ONLY preview PNGs to workspace `final_png/`
    and renders 6-view previews via `render_wt_6view.py` when `--render-preview` is set;
    NEVER writes into War Thunder `UserSkins` unless `--deploy` is explicitly passed!
  - On `--deploy`: builds multi-zone PBR `_n.dds`, coordinates ground accessories + camo tile
    fallback (protecting `net_*` / `optic_glass*`) or aircraft stores + global scratch cleanup,
    exports classic 128-byte DX9 `A8R8G8B8` `.dds` & `.blk` cleanly with zero PNGs in `UserSkins`.

Usage:
  Preview first (Stage C):
    python compose_wt_skin.py --spec skin_spec.json --render-preview
  Deploy after user confirms:
    python compose_wt_skin.py --spec skin_spec.json --deploy
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


def _find_raw_texture(search_dirs, prefix, kind="c"):
    """Find unpacked raw PNG matching prefix and kind ('c', 'a', 'n_normal', 'n_metal_rough')."""
    pl = prefix.lower()
    for d in search_dirs:
        if not d or not os.path.isdir(d):
            continue
        files = sorted(Path(d).glob("*.png"))
        if kind == "n_normal":
            for f in files:
                nl = f.name.lower()
                if nl.startswith(pl) and nl.endswith("_n_normal.png"):
                    return str(f)
        elif kind == "n_metal_rough":
            for f in files:
                nl = f.name.lower()
                if nl.startswith(pl) and nl.endswith("_n_metal_rough.png"):
                    return str(f)
        else:
            # Albedo raw PNG: <prefix>_c.png, <prefix>_c__*.png, <prefix>_a.png, etc.
            for f in files:
                nl = f.name.lower()
                if "_n_" in nl:
                    continue
                if nl == f"{pl}_{kind}.png" or nl.startswith(f"{pl}_{kind}__"):
                    return str(f)
            for f in files:
                nl = f.name.lower()
                if "_n_" in nl:
                    continue
                if nl.startswith(f"{pl}_c") or nl.startswith(f"{pl}_a"):
                    return str(f)
    return None


def _load_opt_gray(path, size):
    if path and os.path.isfile(path):
        im = Image.open(path).convert("L")
        if im.size != size:
            im = im.resize(size, Image.Resampling.BILINEAR)
        return np.array(im, dtype=np.float32) / 255.0
    return None


def _is_glossy_pbr(pbr_preset):
    return str(pbr_preset or "") in {
        "gloss_porcelain", "gloss_metallic", "candy_clearcoat",
        "ceramic_pastel", "air_itasha_silk", "anodized_titanium", "bare_aluminum",
    }


def _load_raw_rgba(path, size):
    """Load raw unpacked PNG preserving native alpha channel if present."""
    im = Image.open(path)
    has_alpha = ("A" in im.getbands())
    im_rgba = im.convert("RGBA")
    if im_rgba.size != size:
        im_rgba = im_rgba.resize(size, Image.Resampling.LANCZOS)
    arr = np.array(im_rgba, dtype=np.float32) / 255.0
    return arr[:, :, :3], (arr[:, :, 3] if has_alpha else None)


def _build_preserve_native_masks(regions, role, size, raw_alpha=None, mech_prot=None, uv_conf=None, rubber_msk=None):
    """
    Build declarative preserve_native_regions masks (preserve_c, preserve_n, restore_alpha_mask)
    strictly before mipmap generation.
    Supported rule modes:
      - 'uv_box'       : uv_bounds=[u0, u1, v0, v1] in [0..1] (uv_origin='bottom' default or 'top')
      - 'mask_file'    : mask_path grayscale PNG (white = preserve native)
      - 'alpha_cutout' : preserves pixels where native raw _c has alpha < cutout_thresh (default 0.98)
      - 'source'       : reuses baked mask ('mech_protect' | 'uv_conflict' | 'wheel_rubber')
    """
    w, h = size
    pres_c = np.zeros((h, w), dtype=np.float32)
    pres_n = np.zeros((h, w), dtype=np.float32)
    pres_a = np.zeros((h, w), dtype=np.float32)
    applied = 0

    for reg in (regions or []):
        tgt = str(reg.get("target") or "all").lower()
        if tgt not in ("all", "*", role.lower()):
            continue
        mode = str(reg.get("mode") or "uv_box").lower()
        m = np.zeros((h, w), dtype=np.float32)

        if mode == "uv_box":
            b = reg.get("uv_bounds") or [0.0, 0.0, 0.0, 0.0]
            if len(b) == 4:
                u0, u1 = sorted([max(0.0, min(1.0, float(b[0]))), max(0.0, min(1.0, float(b[1])))])
                v0, v1 = sorted([max(0.0, min(1.0, float(b[2]))), max(0.0, min(1.0, float(b[3])))])
                origin = str(reg.get("uv_origin") or "bottom").lower()
                x0, x1 = int(round(u0 * w)), int(round(u1 * w))
                if origin == "top":
                    y0, y1 = int(round(v0 * h)), int(round(v1 * h))
                else:
                    y0, y1 = int(round((1.0 - v1) * h)), int(round((1.0 - v0) * h))
                if x1 > x0 and y1 > y0:
                    m[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = 1.0
        elif mode == "mask_file":
            mp = reg.get("mask_path")
            if mp and os.path.isfile(mp):
                m = _load_opt_gray(mp, (w, h))
                if m is None:
                    m = np.zeros((h, w), dtype=np.float32)
        elif mode == "alpha_cutout":
            if raw_alpha is not None:
                th = float(reg.get("cutout_thresh", 0.98))
                m = (raw_alpha < th).astype(np.float32)
        elif mode == "source":
            src_name = str(reg.get("source") or "").lower()
            src_map = {
                "mech_protect": mech_prot,
                "uv_conflict": uv_conf,
                "wheel_rubber": rubber_msk,
            }.get(src_name)
            if src_map is not None:
                m = np.clip(src_map, 0.0, 1.0)

        if float(m.max()) <= 1e-4:
            continue

        feather_px = int(reg.get("feather_px", 0 if mode == "alpha_cutout" else 4))
        if feather_px > 0:
            k = feather_px * 2 + 1
            m = cv2.GaussianBlur(m, (k, k), 0)
        m = np.clip(m, 0.0, 1.0)

        if reg.get("restore_c", True):
            pres_c = np.maximum(pres_c, m)
        if reg.get("restore_n", True):
            pres_n = np.maximum(pres_n, m)
        if reg.get("restore_alpha", mode == "alpha_cutout"):
            pres_a = np.maximum(pres_a, m)
        applied += 1

    return (
        pres_c if applied and float(pres_c.max()) > 1e-4 else None,
        pres_n if applied and float(pres_n.max()) > 1e-4 else None,
        pres_a if applied and float(pres_a.max()) > 1e-4 else None,
        applied,
    )


def main():
    t0 = time.time()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env
    from wt_skin_toolkit import (
        apply_3d_ao_and_edge,
        apply_historical_weathering,
        build_family_variant_blks,
        build_normal_dds_from_preset,
        build_uv_conflict_diagnostic_map,
        compare_revisions,
        extract_aircraft_panel_lines,
        extract_micro_detail,
        generate_aircraft_afterburner_texture,
        generate_aircraft_store_textures,
        generate_ground_accessory_textures,
        get_pbr_preset,
        isolate_decal_layers,
        list_revisions,
        load_design_blueprint,
        load_gray,
        load_rgb,
        pack_wtlive_zip,
        rollback_revision,
        run_subprocess_logged,
        save_revision_snapshot,
        sha256_file,
        verify_skin_delivery,
        write_dx9_dds,
        write_skin_blk,
    )

    ap = argparse.ArgumentParser(description="Declarative War Thunder multi-zone PBR compositor, revision manager & DX9 deployer.")
    ap.add_argument("--spec", required=True, help="Path to skin_spec.json")
    ap.add_argument("--bake-dir", default=None, help="Optional bake directory (defaults to prep bake_dir/spec_<skin_name>)")
    ap.add_argument("--final-dir", default=None, help="Optional workspace final_png directory")
    ap.add_argument("--render-dir", default=None, help="Optional 6-view preview render output directory")
    ap.add_argument("--render-preview", action="store_true", help="Automatically render 6-view GPU preview after compositing")
    ap.add_argument("--fast-preview", action="store_true", help="Fast draft 6-view GPU preview (6 samples, 640x360 tiles, skips saving .blend)")
    ap.add_argument("--closeup", default=None, help="Optional ortho closeup zones: 'auto' (all decal zones), 'all', or comma-separated zone names")
    ap.add_argument("--ruler", action="store_true", help="Overlay metric coordinate ruler grid & safe_zones on closeups")
    ap.add_argument("--skip-qc", action="store_true", help="Skip automatic 3D quantitative integrity QC (qc_wt_skin.py)")
    ap.add_argument("--samples", type=int, default=48, help="Cycles samples for 6-view preview render")
    ap.add_argument("--deploy", action="store_true", help="Export final DX9 .dds & .blk into War Thunder UserSkins (only after preview approval)")
    ap.add_argument("--pack-wtlive", action="store_true", help="With --deploy: pack verified UserSkins folder into a clean WT Live release .zip")
    ap.add_argument("--zip-out", default=None, help="Optional explicit output .zip path for --pack-wtlive")
    ap.add_argument("--skin-dir", default=None, help="Optional explicit deployment directory (defaults to UserSkins/<skin_name>)")
    ap.add_argument("--include-dmg", action="store_true", help="Air only: also write _dmg.dds copies")
    ap.add_argument("--family-blks", action="store_true", help="Also emit multi-variant family .blk files for sibling aircraft/tank variants")
    ap.add_argument("--no-mipmaps", action="store_true", help="Disable DX9 mipmap chain generation (single-mip DDS)")
    ap.add_argument("--revisions-dir", default=None, help="Revision snapshot directory (defaults to <spec_dir>/revisions)")
    ap.add_argument("--rev-label", default=None, help="Optional label stored with auto revision snapshot")
    ap.add_argument("--no-snapshot", action="store_true", help="Skip automatic revision snapshot archival")
    ap.add_argument("--list-revisions", action="store_true", help="List saved revision snapshots and exit")
    ap.add_argument("--rollback", default=None, help="Rollback --spec to specified revision (e.g. 1, rev_001, prev) and exit")
    ap.add_argument("--compare", default=None, help="Compare two revisions side-by-side (e.g. '1,2' or '1,latest') and exit")
    ap.add_argument("--compare-out", default=None, help="Optional output PNG path for --compare")
    ap.add_argument("--export-studio", action="store_true", help="Generate offline 3D/2D interactive studio_preview.html alongside preview")
    ap.add_argument("--brief", action="store_true", help="Compact JSON receipt mode (redirects verbose child Blender/QC logs to _logs/)")
    ap.add_argument("--game-dir", default=None)
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--blender-exe", default=None)
    args = ap.parse_args()

    spec_path = Path(args.spec).resolve()
    revisions_dir = Path(args.revisions_dir) if args.revisions_dir else (spec_path.parent / "revisions")

    # Standalone P1-5 Revision Management commands (fast, no Blender required)
    if args.list_revisions:
        revs = list_revisions(str(revisions_dir))
        if args.brief:
            print(json.dumps({"ok": True, "step": "list_revisions", "count": len(revs), "revisions": [
                {"rev": r["rev"], "rev_id": r["rev_id"], "ts": r["timestamp"], "label": r.get("label"),
                 "style": r.get("style"), "pbr": r.get("pbr_preset"), "qc": r.get("qc_verdict"), "decals": r.get("decal_count")}
                for r in revs
            ]}, ensure_ascii=False))
        else:
            print(f"=== Revisions ({len(revs)}) in {revisions_dir} ===")
            for r in revs:
                print(f"  {r['rev_id']} | {r['timestamp']} | {r.get('style')}/{r.get('pbr_preset')} | QC={r.get('qc_verdict')} | decals={r.get('decal_count')} | {r.get('label','')}")
        return

    if args.rollback:
        rb = rollback_revision(str(revisions_dir), args.rollback, str(spec_path))
        print(json.dumps(rb, ensure_ascii=False, indent=None if args.brief else 2))
        return

    if args.compare:
        parts_cmp = [p.strip() for p in args.compare.split(",") if p.strip()]
        if len(parts_cmp) != 2:
            raise SystemExit("ERROR: --compare expects two comma-separated revision IDs, e.g. --compare 1,2 or --compare 1,latest")
        cmp_res = compare_revisions(str(revisions_dir), parts_cmp[0], parts_cmp[1], out_png_path=args.compare_out)
        print(json.dumps(cmp_res, ensure_ascii=False, indent=None if args.brief else 2))
        return

    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    prof = json.loads(Path(spec["profile_path"]).read_text(encoding="utf-8-sig"))

    inferred_work = args.work_dir or str(Path(prof["gltf_path"]).resolve().parent.parent.parent)
    env = resolve_env(game_dir=args.game_dir, work_dir=inferred_work, blender_exe=args.blender_exe)
    work_dir = Path(env["work_dir"])
    prof_unit_id = prof["unit_id"]
    unit_id = spec.get("unit_id") or prof_unit_id
    vtype = prof.get("vehicle_type", "ground")
    is_air = (vtype == "air")
    skin_name = spec.get("skin_name") or f"{unit_id}_custom"

    prep_bake_dir = Path(prof["bake_dir"])
    bake_dir = Path(args.bake_dir) if args.bake_dir else (prep_bake_dir / f"spec_{skin_name}")
    manifest_path = bake_dir / "bake_manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"ERROR: bake_manifest.json not found at {manifest_path}. Run bake_wt_skin.py first.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))

    final_dir = Path(args.final_dir) if args.final_dir else (work_dir / "final_png" / skin_name)
    final_dir.mkdir(parents=True, exist_ok=True)

    # Resolve PBR preset & palette
    pbr_preset_name = manifest.get("pbr_preset") or spec.get("pbr_preset") or ("air_itasha_silk" if is_air else "gloss_porcelain")
    pbr_cfg = get_pbr_preset(pbr_preset_name)
    palette_rgb = {
        "primary_base": (235, 240, 246),
        "secondary_panel": (178, 206, 232),
        "dark_frame": (34, 42, 56),
        "accent_stripe": (78, 178, 224),
        "trim_highlight": (218, 194, 142),
    }
    bp_path = spec.get("blueprint_path")
    if bp_path and os.path.isfile(bp_path):
        bp = load_design_blueprint(bp_path)
        palette_rgb.update(bp["colors_rgb"])
        if bp["pbr_preset"] == pbr_preset_name:
            pbr_cfg = dict(bp["pbr_calibrated"])

    pbr_cfg = dict(pbr_cfg)
    for pk, pv in (spec.get("pbr_override") or {}).items():
        if pv is not None:
            pbr_cfg[pk] = pv

    base_coat_cfg = spec.get("base_coat") or {}
    protect_uv_conflicts = bool(base_coat_cfg.get("protect_uv_conflicts", True))
    panel_lines_mode = str(base_coat_cfg.get("panel_lines_mode") or ("pure_normal" if is_air else "micro_detail")).lower()

    raw_search = [
        str(work_dir / "raw_textures" / prof_unit_id),
        str(work_dir / "raw_textures" / unit_id),
        str(Path(prof["gltf_path"]).parent),
    ]

    # Group baked decals by target part
    decals_by_target = {}
    for d in manifest.get("decals") or []:
        decals_by_target.setdefault(d["target"], []).append(d)

    # Optional P1: Geometry-guided multi-view 2D->3D transfer (OrthoTex Route C)
    mv_cfg = spec.get("multiview_transfer") or {}
    mv_manifest = None
    if mv_cfg.get("enabled") and (mv_cfg.get("views") or {}):
        mv_script = Path(__file__).resolve().parent / "wt_multiview_transfer.py"
        if mv_script.is_file():
            mv_out = bake_dir / "_multiview"
            mv_out.mkdir(parents=True, exist_ok=True)
            mv_res = int(mv_cfg.get("res") or manifest["parts"].get("body", {}).get("size", [2048])[0])
            base_hex = "#{:02X}{:02X}{:02X}".format(*[int(c) for c in palette_rgb["primary_base"]])
            mv_cmd = [
                sys.executable, str(mv_script),
                "--profile", str(spec["profile_path"]),
                "--out-dir", str(mv_out),
                "--res", str(mv_res),
                "--base-color", str(mv_cfg.get("base_color") or base_hex),
                "--blend-levels", str(int(mv_cfg.get("blend_levels", 3))),
                "--diffusion-max-m", str(float(mv_cfg.get("diffusion_max_m", 0.80))),
                "--diffusion-iters", str(int(mv_cfg.get("diffusion_iters", 12))),
            ]
            for vn, vp in (mv_cfg.get("views") or {}).items():
                mv_cmd.extend(["--view", f"{vn}={vp}"])
            if mv_cfg.get("mirror_lr", True):
                mv_cmd.append("--mirror-lr")
            if mv_cfg.get("ortho_meta"):
                mv_cmd.extend(["--ortho-meta", str(mv_cfg["ortho_meta"])])
            if args.blender_exe:
                mv_cmd.extend(["--blender-exe", args.blender_exe])
            mv_log = final_dir / "_logs" / "multiview_transfer.log"
            mres = run_subprocess_logged(mv_cmd, log_path=str(mv_log), brief=args.brief)
            mv_mp = mv_out / "multiview_manifest.json"
            if mres.returncode == 0 and mv_mp.is_file():
                mv_manifest = json.loads(mv_mp.read_text(encoding="utf-8"))

    composed_parts = {}
    decal_report = {}
    diag_report = {}
    preserve_regions_cfg = spec.get("preserve_native_regions") or []

    for role, pinfo in manifest["parts"].items():
        w, h = int(pinfo["size"][0]), int(pinfo["size"][1])
        prefix = pinfo["prefix"]
        suf = pinfo.get("albedo_suffix", "c")

        base_c = load_rgb(pinfo["base_c"], (w, h))
        mv_anchor_msk = None
        if mv_manifest and role in (mv_manifest.get("roles") or {}):
            r_mv = mv_manifest["roles"][role]
            mv_f = r_mv.get("final_png")
            mv_a = r_mv.get("hard_anchor_lock_png")
            if mv_f and os.path.isfile(mv_f):
                mv_rgb = load_rgb(mv_f, (w, h))
                mv_op = float(np.clip(mv_cfg.get("opacity", 1.0), 0.0, 1.0))
                base_c = base_c * (1.0 - mv_op) + mv_rgb * mv_op
            if mv_a and os.path.isfile(mv_a):
                mv_anchor_msk = load_gray(mv_a, (w, h))
        zones_rgb = load_rgb(pinfo["zones_msk"], (w, h))
        accent_msk = zones_rgb[:, :, 0]
        dark_msk = zones_rgb[:, :, 1]
        metal_msk = zones_rgb[:, :, 2]

        phys_rgb = load_rgb(pinfo["phys_msk"], (w, h)) if pinfo.get("phys_msk") and os.path.isfile(pinfo["phys_msk"]) else None
        rubber_msk = phys_rgb[:, :, 0] if phys_rgb is not None else None
        hub_msk = phys_rgb[:, :, 1] if phys_rgb is not None else None
        chrome_msk = phys_rgb[:, :, 2] if phys_rgb is not None else None
        if chrome_msk is not None:
            metal_msk = np.clip(np.maximum(metal_msk, chrome_msk), 0.0, 1.0)

        # Load prep UV guards & 3D AO / Edge masks
        if role == "body":
            m_lfull = _load_opt_gray(str(prep_bake_dir / "body_lfull.png"), (w, h))
            m_rfull = _load_opt_gray(str(prep_bake_dir / "body_rfull.png"), (w, h))
            uv_conf = _load_opt_gray(str(prep_bake_dir / "body_uv_conflict.png"), (w, h)) if protect_uv_conflicts else None
            ao_3d = _load_opt_gray(str(prep_bake_dir / "body_3d_ao.png"), (w, h))
            edge_w = _load_opt_gray(str(prep_bake_dir / "body_edge.png"), (w, h))
            mech_prot = _load_opt_gray(str(prep_bake_dir / "air_mech_protect.png"), (w, h)) if is_air else None
        elif role == "turret":
            m_lfull = _load_opt_gray(str(prep_bake_dir / "turret_lfull_msk.png"), (w, h))
            m_rfull = _load_opt_gray(str(prep_bake_dir / "turret_rfull_msk.png"), (w, h))
            uv_conf = _load_opt_gray(str(prep_bake_dir / "turret_uv_conflict.png"), (w, h)) if protect_uv_conflicts else None
            ao_3d = _load_opt_gray(str(prep_bake_dir / "turret_3d_ao.png"), (w, h))
            edge_w = _load_opt_gray(str(prep_bake_dir / "turret_edge.png"), (w, h))
            mech_prot = None
        else:
            m_lfull = m_rfull = uv_conf = mech_prot = None
            ao_3d = _load_opt_gray(str(prep_bake_dir / f"{role}_3d_ao.png"), (w, h))
            edge_w = _load_opt_gray(str(prep_bake_dir / f"{role}_edge.png"), (w, h))

        if ao_3d is None:
            ao_3d = np.ones((h, w), dtype=np.float32)

        # Isolate & composite all declarative decals on this part
        col = base_c.copy()

        # For dual_lr_split base coats, paint genuinely mirrored L/R shared UV pixels (e.g. shared side-skirt flaps / front mudguards)
        # cleanly in dark_frame so neither side gets half-light/half-dark UV bleed artifacts.
        if manifest.get("pattern") == "dual_lr_split" and m_lfull is not None and m_rfull is not None:
            shared_lr = ((m_lfull > 0.30) & (m_rfull > 0.30)).astype(np.float32)
            shared_lr = cv2.GaussianBlur(shared_lr, (3, 3), 0)[:, :, None]
            drk_col = np.array([c / 255.0 for c in palette_rgb["dark_frame"]], dtype=np.float32)[None, None, :]
            col = col * (1.0 - shared_lr) + drk_col * shared_lr
            dark_msk = np.clip(np.maximum(dark_msk, shared_lr[:, :, 0]), 0.0, 1.0)

        art_union = np.zeros((h, w), dtype=np.float32)
        if mv_anchor_msk is not None:
            art_union = np.clip(np.maximum(art_union, mv_anchor_msk * 0.85), 0.0, 1.0)
        part_decals = decals_by_target.get(role, [])
        skipped_decals = []
        valid_part_decals = []
        if part_decals:
            layer_inputs = []
            decal_cols = {}
            for d in part_decals:
                # Localized decal error isolation: one corrupt/missing baked decal never aborts healthy layers
                try:
                    dc = load_rgb(d["baked_c"], (w, h))
                    dm = load_gray(d["baked_m"], (w, h))
                except Exception as exc:
                    skipped_decals.append({"id": d.get("id"), "zone": d.get("zone"), "error": str(exc)})
                    print(f"WARN: isolated decal error on '{d.get('id')}' ({exc}); keeping other layers intact.")
                    continue
                valid_part_decals.append(d)
                decal_cols[d["id"]] = dc
                layer_inputs.append({
                    "id": d["id"],
                    "zone": d["zone"],
                    "mask": dm,
                    "z_order": d["z_order"],
                    "allow_uv_conflict": d.get("allow_uv_conflict", False),
                    "allow_lr_mirror": d.get("allow_lr_mirror", False),
                })
            if skipped_decals:
                decal_report["_skipped_decals_" + role] = skipped_decals

            if layer_inputs:
                wheel_guard = np.clip(rubber_msk + hub_msk, 0.0, 1.0) if (rubber_msk is not None and hub_msk is not None) else rubber_msk
                iso_map, art_union, stats = isolate_decal_layers(
                    layer_inputs,
                    m_lfull=m_lfull,
                    m_rfull=m_rfull,
                    wheel_mask=wheel_guard,
                    uv_conflict=uv_conf,
                    mech_protect=mech_prot,
                )
                decal_report.update(stats)

                # Save final isolated UV masks so qc_wt_skin.py can audit true 3D visibility & notches
                iso_dir = final_dir / "_iso_masks"
                iso_dir.mkdir(parents=True, exist_ok=True)
                for lid, m_arr in iso_map.items():
                    Image.fromarray(np.clip(m_arr * 255.0, 0, 255).astype(np.uint8), "L").save(str(iso_dir / f"{lid}_iso.png"))

                # Composite in ascending z_order
                for d in sorted(valid_part_decals, key=lambda x: (int(x["z_order"]), x["index"])):
                    m_iso = iso_map[d["id"]][:, :, None]
                    col = col * (1.0 - m_iso) + decal_cols[d["id"]] * m_iso
            else:
                iso_map = {}
        part_decals = valid_part_decals

        # P0-1 (OrthoTex Open Question #2): Build declarative intentional design-boundary mask
        # Combines decal edges, base-coat zone splits (accent/dark/metal), and interior base_c transitions
        # so qc_wt_skin.py can strictly separate intentional color splits from true artifact UV seams.
        diag_dir = final_dir / "_diagnostics"
        diag_dir.mkdir(parents=True, exist_ok=True)
        k_edge = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        k_pad = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
        design_bnd = np.zeros((h, w), dtype=np.uint8)
        for zm in (accent_msk, dark_msk, metal_msk, mech_prot):
            if zm is not None:
                z_bin = (zm > 0.25).astype(np.uint8) * 255
                z_grad = cv2.morphologyEx(z_bin, cv2.MORPH_GRADIENT, k_edge)
                design_bnd = np.maximum(design_bnd, z_grad)
        if part_decals:
            for d in part_decals:
                m_iso_u8 = (iso_map[d["id"]] > 0.15).astype(np.uint8) * 255
                d_grad = cv2.morphologyEx(m_iso_u8, cv2.MORPH_GRADIENT, k_edge)
                design_bnd = np.maximum(design_bnd, d_grad)
            # Inside decal interiors, strong local artwork color gradients (e.g. crisp vector stripes/text)
            # are also intentional design features rather than projection seam errors.
            if art_union.max() > 0.15:
                art_u8 = (art_union > 0.35).astype(np.uint8) * 255
                art_eroded = cv2.erode(art_u8, k_edge)
                col_u8 = np.clip(col * 255.0, 0, 255).astype(np.uint8)
                gx = cv2.Sobel(col_u8, cv2.CV_32F, 1, 0, ksize=3)
                gy = cv2.Sobel(col_u8, cv2.CV_32F, 0, 1, ksize=3)
                gmag = np.sqrt((gx * gx + gy * gy).sum(axis=2))
                art_edges = ((gmag > 95.0) & (art_eroded > 0)).astype(np.uint8) * 255
                design_bnd = np.maximum(design_bnd, art_edges)
        if design_bnd.max() > 0:
            design_bnd = cv2.dilate(design_bnd, k_pad)
        design_bnd_path = diag_dir / f"{role}_design_boundary.png"
        Image.fromarray(design_bnd, "L").save(str(design_bnd_path))

        # Extract raw rivets / aviation panel lines & wood mask
        raw_c_path = _find_raw_texture(raw_search, prefix, kind=suf)
        raw_n_path = _find_raw_texture(raw_search, prefix, kind="n_normal")
        raw_mr_path = _find_raw_texture(raw_search, prefix, kind="n_metal_rough")

        wood_msk = None
        raw_c_alpha = None
        if raw_c_path:
            raw_c_rgb, raw_c_alpha = _load_raw_rgba(raw_c_path, (w, h))
            if is_air:
                raw_n_rgb = load_rgb(raw_n_path, (w, h)) if raw_n_path else None
                micro_hi = extract_aircraft_panel_lines(
                    raw_c_rgb, raw_n_rgb,
                    line_strength=0.40,
                    pure_normal=(panel_lines_mode == "pure_normal"),
                )
            else:
                micro_hi, wood_msk = extract_micro_detail(raw_c_rgb, detect_wood=True)
        else:
            raw_c_rgb = None
            micro_hi = np.ones((h, w), dtype=np.float32)

        final_rgb = apply_3d_ao_and_edge(
            col, ao_3d, micro_hi,
            edge_wear=edge_w,
            art_mask=art_union,
            preset=pbr_cfg,
        )

        # Optional historical / realistic weathering (panel tonal variation, irregular steel chipping, crevice dirt/grime)
        chip_msk = dirt_msk = panel_var_msk = None
        w_cfg = spec.get("weathering") or {}
        if w_cfg.get("enabled", False):
            final_rgb, chip_msk, dirt_msk, panel_var_msk = apply_historical_weathering(
                final_rgb, ao_3d,
                edge_wear=edge_w,
                art_mask=art_union,
                panel_variation=float(w_cfg.get("panel_variation", 0.035)),
                chipping_strength=float(w_cfg.get("chipping_strength", 0.40)),
                dirt_strength=float(w_cfg.get("dirt_strength", 0.22)),
                grime_strength=float(w_cfg.get("grime_strength", 0.28)),
                dirt_color=tuple(w_cfg.get("dirt_color", (0.30, 0.26, 0.20))),
                chip_color=tuple(w_cfg.get("chip_color", (0.66, 0.68, 0.71))),
                seed=int(w_cfg.get("seed", 42)),
            )

        # Preserve native aircraft landing gear bays & exhaust nozzles inside air_mech_protect
        if is_air and mech_prot is not None and raw_c_rgb is not None:
            mp3 = np.clip(mech_prot, 0.0, 1.0)[:, :, None]
            final_rgb = final_rgb * (1.0 - mp3) + raw_c_rgb * mp3

        # P1-4: Declarative preserve_native_regions (restore native _c, Alpha, and _n strictly before mipmap generation)
        pres_c_msk, pres_n_msk, pres_a_msk, pres_cnt = _build_preserve_native_masks(
            preserve_regions_cfg, role, (w, h),
            raw_alpha=raw_c_alpha, mech_prot=mech_prot, uv_conf=uv_conf, rubber_msk=rubber_msk,
        )
        if pres_c_msk is not None and raw_c_rgb is not None:
            pc3 = pres_c_msk[:, :, None]
            final_rgb = final_rgb * (1.0 - pc3) + raw_c_rgb * pc3

        out_alpha_mask = None
        if pres_a_msk is not None and raw_c_alpha is not None:
            base_a = 0.0 if not is_air else 1.0
            out_alpha_mask = np.clip(base_a * (1.0 - pres_a_msk) + raw_c_alpha * pres_a_msk, 0.0, 1.0)

        # P1-4: Emit orange shared-pixel conflict & native-preserve diagnostic map in workspace _diagnostics/
        if uv_conf is not None or (m_lfull is not None and m_rfull is not None) or pres_c_msk is not None:
            diag_p = final_dir / "_diagnostics" / f"{prefix}_conflict_diag.png"
            diag_report[role] = build_uv_conflict_diagnostic_map(
                final_rgb, uv_conflict_mask=uv_conf,
                lfull_mask=m_lfull, rfull_mask=m_rfull,
                preserve_mask=pres_c_msk, out_path=str(diag_p),
            )

        out_png = final_dir / f"{prefix}_{suf}.png"
        Image.fromarray(np.clip(final_rgb * 255.0, 0, 255).astype(np.uint8), "RGB").save(str(out_png))
        if not args.brief:
            extra_pres = f", preserve_regions={pres_cnt}" if pres_cnt else ""
            print(f"COMPOSED PREVIEW PNG: {out_png.name} ({w}x{h}{extra_pres})")

        composed_parts[role] = {
            "prefix": prefix,
            "suffix": suf,
            "size": (w, h),
            "rgb": final_rgb,
            "alpha_mask": out_alpha_mask,
            "preserve_n_msk": pres_n_msk,
            "art_union": art_union,
            "accent_msk": accent_msk,
            "dark_msk": dark_msk,
            "metal_msk": metal_msk,
            "hub_msk": hub_msk,
            "rubber_msk": rubber_msk,
            "wood_msk": wood_msk,
            "edge_w": edge_w,
            "chip_msk": chip_msk,
            "dirt_msk": dirt_msk,
            "panel_var_msk": panel_var_msk,
            "mech_prot": mech_prot,
            "raw_n_path": raw_n_path,
            "raw_mr_path": raw_mr_path,
            "preview_png": str(out_png),
        }

    # Emit compose_report.json with per-decal retention & UV-conflict diagnostics
    report = {
        "unit_id": unit_id,
        "skin_name": skin_name,
        "vehicle_type": vtype,
        "pbr_preset": pbr_preset_name,
        "final_dir": str(final_dir),
        "deployed": bool(args.deploy),
        "decal_isolation_stats": decal_report,
        "conflict_diagnostics": diag_report,
        "multiview_transfer": mv_manifest,
    }
    report_path = final_dir / "compose_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if decal_report and not args.brief:
        print("=== Decal UV-Isolation Summary ===")
        for did, st in decal_report.items():
            warn = f"  [WARN: {st['warning']}]" if st.get("warning") else "  [OK]"
            print(f"  {did:24s} | zone={st['zone']:14s} | kept={st['retained_pct']:5.1f}% ({st['isolated_px']}/{st['raw_px']} px){warn}")

    # Automatic P1 3D Quantitative Integrity, Notch & Surface Checks Auto-QC (qc_wt_skin.py)
    qc_report = None
    qc_log = final_dir / "_logs" / "qc_outer.log"
    if (not args.skip_qc) and decal_report:
        qc_script = Path(__file__).resolve().parent / "qc_wt_skin.py"
        if qc_script.is_file():
            qc_out = final_dir / "qc_report.json"
            qc_cmd = [
                sys.executable, str(qc_script),
                "--spec", str(spec_path),
                "--bake-dir", str(bake_dir),
                "--final-dir", str(final_dir),
                "--out", str(qc_out),
            ]
            if args.brief:
                qc_cmd.append("--brief")
            if args.blender_exe:
                qc_cmd.extend(["--blender-exe", args.blender_exe])
            qres = run_subprocess_logged(qc_cmd, log_path=str(qc_log), brief=args.brief)
            if qres.returncode == 0 and qc_out.is_file():
                qc_report = json.loads(qc_out.read_text(encoding="utf-8"))

    # Optional automatic 6-view preview render (Stage C) + P2 ortho closeups/ruler
    preview_6view_path = None
    render_log = final_dir / "_logs" / "render_6view.log"
    if args.render_preview or args.fast_preview:
        blender_exe = env["blender_exe"]
        if not blender_exe or not os.path.isfile(blender_exe):
            raise SystemExit("ERROR: --render-preview requires Blender executable.")
        render_dir = Path(args.render_dir) if args.render_dir else (work_dir / "renders" / f"{skin_name}_6view")
        render_dir.mkdir(parents=True, exist_ok=True)
        render_script = Path(__file__).resolve().parent / "render_wt_6view.py"
        phys_for_render = manifest["parts"].get("body", {}).get("phys_msk")
        r_cmd = [
            blender_exe, "-b", "--python", str(render_script), "--",
            "--profile", str(spec["profile_path"]),
            "--final-dir", str(final_dir),
            "--out-dir", str(render_dir),
            "--label-prefix", skin_name + (" [FAST]" if args.fast_preview else ""),
            "--samples", str(args.samples),
        ]
        if args.fast_preview:
            r_cmd.append("--fast-preview")
        else:
            r_cmd.extend(["--out-blend", str(render_dir / f"{skin_name}_inspect.blend")])
        if phys_for_render and os.path.isfile(phys_for_render):
            r_cmd.extend(["--phys-mask", phys_for_render])
        if _is_glossy_pbr(pbr_preset_name):
            r_cmd.append("--gloss")
        if args.closeup:
            if args.closeup.strip().lower() == "auto":
                zones_used = sorted({d["zone"] for d in (manifest.get("decals") or []) if d.get("zone")})
                if zones_used:
                    r_cmd.extend(["--closeup", ",".join(zones_used)])
            else:
                r_cmd.extend(["--closeup", args.closeup])
            if args.ruler:
                r_cmd.append("--ruler")
        if not args.brief:
            print(f"RENDERING 6-VIEW PREVIEW -> {render_dir}")
        res = run_subprocess_logged(r_cmd, log_path=str(render_log), brief=args.brief)
        if res.returncode != 0:
            raise SystemExit(f"ERROR: render_wt_6view.py failed with code {res.returncode}")
        preview_6view_path = str(render_dir / f"{prof_unit_id}_6view.png")
        if not args.brief:
            print(f"PREVIEW_6VIEW_READY: {preview_6view_path}")

    # P1-5: Auto-snapshot revision (spec + QC + 6-view preview) into <spec_dir>/revisions/rev_NNN/
    rev_info = None
    if not args.no_snapshot:
        qc_p = final_dir / "qc_report.json"
        rev_info = save_revision_snapshot(
            str(revisions_dir),
            str(spec_path),
            qc_report_path=str(qc_p) if qc_p.is_file() else None,
            preview_6view_path=preview_6view_path,
            compose_report_path=str(report_path),
            label=args.rev_label,
            dedup=True,
        )

    # P2-7: Optional offline 3D/2D interactive studio_preview.html export
    studio_html_path = None
    if args.export_studio:
        from export_studio_preview import export_studio_html
        st_out = spec_path.parent / "studio_preview.html"
        st_res = export_studio_html(
            str(st_out), spec_path=str(spec_path),
            final_dir=str(final_dir),
            render_dir=str(Path(preview_6view_path).parent) if preview_6view_path else args.render_dir,
        )
        studio_html_path = st_res["studio_html"]
        if not args.brief:
            print(f"STUDIO_PREVIEW_READY: {studio_html_path} ({st_res['size_kb']} KB, {st_res['rendered_tris']} tris)")

    def _emit_brief_receipt(deployed_flag, deployed_dir=None, deployed_files=0, verify_res=None, receipt_path=None, zip_res=None):
        non_pass_qc = []
        surf_brief = None
        if qc_report:
            non_pass_qc = [
                {"id": d["id"], "status": d["status"], "vis_pct": d["visible_completeness_pct"],
                 "issues": d["issues"], "patch": d.get("suggested_spec_patch")}
                for d in qc_report.get("decals") or [] if d.get("status") != "pass"
            ]
            sc = qc_report.get("surface_checks") or {}
            surf_brief = {
                "uv_seams": {
                    k: {
                        "p90_de": v["p90_delta_e"],
                        "hi_pct": v["high_contrast_seam_pct"],
                        "artifact_p90_de": v.get("artifact_p90_delta_e"),
                        "artifact_hi_pct": v.get("artifact_high_contrast_pct"),
                        "intentional_exempt": v.get("intentional_boundary_seams"),
                        "status": v["status"],
                    }
                    for k, v in (sc.get("uv_seam_audit") or {}).items()
                },
                "mip_retention": {k: v["contrast_retention_pct"] for k, v in (sc.get("mipmap_readability") or {}).items()},
                "mirrored_text_risks": [r["id"] for r in (sc.get("mirrored_text_risks") or [])],
            }
        low_ret = {k: v["retained_pct"] for k, v in decal_report.items() if v.get("warning")}
        payload = {
            "ok": True, "step": "deploy" if deployed_flag else "compose_preview",
            "skin_name": skin_name, "elapsed_s": round(time.time() - t0, 2),
            "deployed": deployed_flag,
            "revision": rev_info["rev_id"] if rev_info else None,
            "preview_6view": preview_6view_path,
            "studio_html": studio_html_path,
            "qc_verdict": qc_report["verdict"] if qc_report else "skipped",
            "qc_counts": {"pass": qc_report["passed"], "warn": qc_report["warned"], "fail": qc_report["failed"]} if qc_report else None,
            "qc_non_pass": non_pass_qc,
            "surface_checks": surf_brief,
            "conflict_diag": {k: {"uv_conf_pct": v["uv_conflict_pct"], "lr_pct": v["lr_mirror_shared_pct"], "pres_pct": v["native_preserved_pct"]}
                              for k, v in diag_report.items()},
            "low_retention_decals": low_ret,
            "skin_dir": str(deployed_dir) if deployed_dir else None,
            "deployed_files": deployed_files if deployed_flag else 0,
            "delivery_verdict": verify_res["verdict"] if verify_res else None,
            "delivery_receipt": str(receipt_path) if receipt_path else None,
            "wtlive_zip": zip_res["zip_path"] if zip_res else None,
        }
        print(json.dumps(payload, ensure_ascii=False))

    # Strict Preview-Before-Deploy Gate
    if not args.deploy:
        if args.brief:
            _emit_brief_receipt(False)
        else:
            rev_tag = f" [saved {rev_info['rev_id']}]" if rev_info else ""
            print(f"PREVIEW_ONLY_COMPLETE{rev_tag} (UserSkins untouched). Pass --deploy after confirming 6-view preview.")
        return

    # ---------------- Confirmed DX9 Deployment to UserSkins ----------------
    if args.skin_dir:
        skin_dir = Path(args.skin_dir)
    elif env.get("userskins_dir"):
        skin_dir = Path(env["userskins_dir"]) / skin_name
    else:
        raise SystemExit("ERROR: War Thunder UserSkins directory not found. Pass --skin-dir or --game-dir.")
    skin_dir.mkdir(parents=True, exist_ok=True)

    tpl_info = prof.get("template_blk_info") or {}
    replace_pairs = []
    tex_prefixes = []

    gen_mips = (not args.no_mipmaps)
    for role, cp in composed_parts.items():
        pref = cp["prefix"]
        suf = cp["suffix"]
        w, h = cp["size"]

        # Map airframe/armor prefix to exact template BLK 'from' prefix when available
        from_pref = pref
        if is_air and role == "body" and tpl_info.get("airframe_from_prefix"):
            from_pref = tpl_info["airframe_from_prefix"]
            suf = tpl_info.get("albedo_suffix", suf)

        out_c = f"{pref}_{suf}.dds"
        out_n = f"{pref}_n.dds"
        write_dx9_dds(
            cp["rgb"], str(skin_dir / out_c),
            vehicle_type=vtype,
            alpha_mask=cp.get("alpha_mask"),
            generate_mipmaps=gen_mips,
        )

        if cp["raw_n_path"] and cp["raw_mr_path"]:
            build_normal_dds_from_preset(
                cp["raw_n_path"], cp["raw_mr_path"], str(skin_dir / out_n), (w, h),
                preset=pbr_cfg,
                accent_mask=cp["accent_msk"],
                dark_mask=cp["dark_msk"],
                art_mask=cp["art_union"],
                metal_mask=cp["metal_msk"],
                hub_mask=cp["hub_msk"],
                rubber_mask=cp["rubber_msk"],
                wood_mask=cp["wood_msk"],
                edge_mask=cp["edge_w"],
                mech_preserve_mask=cp["mech_prot"],
                preserve_native_mask=cp.get("preserve_n_msk"),
                panel_var_mask=cp.get("panel_var_msk"),
                dirt_mask=cp.get("dirt_msk"),
                chip_mask=cp.get("chip_msk"),
                generate_mipmaps=gen_mips,
            )
            if from_pref == pref:
                tex_prefixes.append(pref)
            else:
                replace_pairs.append((f"{from_pref}_{suf}*", out_c))
                replace_pairs.append((f"{tpl_info.get('normal_from_prefix') or from_pref}_n*", out_n))
            if is_air and args.include_dmg:
                out_c_dmg = f"{pref}_{suf}_dmg.dds"
                out_n_dmg = f"{pref}_n_dmg.dds"
                write_dx9_dds(cp["rgb"], str(skin_dir / out_c_dmg), vehicle_type="air", generate_mipmaps=gen_mips)
                import shutil
                shutil.copy2(str(skin_dir / out_n), str(skin_dir / out_n_dmg))
                if from_pref != pref:
                    replace_pairs.append((f"{from_pref}_{suf}_dmg*", out_c_dmg))
                    replace_pairs.append((f"{from_pref}_n_dmg*", out_n_dmg))
        else:
            replace_pairs.append((f"{from_pref}_{suf}*", out_c))

    # Coordinate external stores & optional theme afterburner flame (air) or accessories + camo tile fallback (ground)
    if is_air:
        stores = list(tpl_info.get("store_prefixes") or [])
        for sk in (prof.get("secondary_air_groups") or {}).keys():
            if sk not in stores:
                stores.append(sk)
        if stores:
            replace_pairs.extend(generate_aircraft_store_textures(
                str(skin_dir), stores,
                base_rgb=palette_rgb["primary_base"],
                accent_rgb=palette_rgb["accent_stripe"],
                pbr_preset=pbr_cfg,
            ))
        ab_mode = str(spec.get("afterburner") or "off").lower()
        if ab_mode == "auto":
            ab_mode = "theme" if manifest.get("style") in ("itasha_clean", "astral_elegance", "cyber_mecha", "racing_livery", "stealth_blackgold") else "off"
        if ab_mode in ("theme", "none"):
            replace_pairs.extend(generate_aircraft_afterburner_texture(
                str(skin_dir),
                accent_rgb=palette_rgb["accent_stripe"],
                trim_rgb=palette_rgb["trim_highlight"],
                mode=ab_mode,
                generate_mipmaps=gen_mips,
            ))
    else:
        accs = list(tpl_info.get("ground_accessory_prefixes") or [])
        for ak in (prof.get("ground_accessory_groups") or {}).keys():
            if ak not in accs:
                accs.append(ak)
        # Skip accessory prefixes already baked as first-class parts/addons (avoids
        # duplicate DDS/BLK entries such as Freccia's freccia_mg in both lists).
        baked_prefixes = {cp["prefix"] for cp in composed_parts.values()}
        accs = [a for a in accs if a not in baked_prefixes]
        camo_tiles = list(tpl_info.get("camo_tile_slots") or [])
        if accs or camo_tiles:
            replace_pairs.extend(generate_ground_accessory_textures(
                str(skin_dir), accs,
                base_rgb=palette_rgb["primary_base"],
                dark_rgb=palette_rgb["dark_frame"],
                metal_rgb=palette_rgb["trim_highlight"],
                pbr_preset=pbr_cfg,
                camo_tile_slots=camo_tiles,
            ))

    use_set_tex = bool(tpl_info.get("uses_set_tex", False))
    use_camo_param = bool(tpl_info.get("uses_camo_param", False))
    clean_air = bool(is_air and pbr_preset_name in ("air_itasha_silk", "gloss_porcelain", "gloss_metallic", "candy_clearcoat", "ceramic_pastel", "anodized_titanium", "carbon_stealth"))

    # Optional multi-variant family BLKs (P2-6: UV-compatibility classified + auto gap-slot texture filling)
    extra_unit_blks = None
    family_compat_report = None
    extra_units = list(spec.get("extra_units") or [])
    if args.family_blks or extra_units:
        body_cp = composed_parts.get("body")
        prim_pref = (tpl_info.get("airframe_from_prefix") if is_air else None) or (body_cp["prefix"] if body_cp else None)
        suf_main = tpl_info.get("albedo_suffix", "c") if is_air else "c"
        full_base_pairs = []
        for p in tex_prefixes:
            full_base_pairs.append((f"{p}_{suf_main}*", f"{p}_{suf_main}.dds"))
            full_base_pairs.append((f"{p}_n*", f"{p}_n.dds"))
            if is_air and args.include_dmg:
                full_base_pairs.append((f"{p}_{suf_main}_dmg*", f"{p}_{suf_main}_dmg.dds"))
                full_base_pairs.append((f"{p}_n_dmg*", f"{p}_n_dmg.dds"))
        full_base_pairs.extend(replace_pairs)
        tpl_dir_hint = str(Path(tpl_info["blk_path"]).parent) if tpl_info.get("blk_path") else None
        extra_unit_blks, family_compat_report = build_family_variant_blks(
            unit_id, full_base_pairs, prim_pref,
            extra_units=extra_units,
            vehicle_type=vtype,
            userskins_dir=env.get("userskins_dir"),
            template_dir=tpl_dir_hint,
            skin_dir=str(skin_dir),
            base_rgb=palette_rgb["primary_base"],
            accent_rgb=palette_rgb["accent_stripe"],
            pbr_preset=pbr_cfg,
            generate_mipmaps=gen_mips,
            return_report=True,
        )
        if not args.brief and family_compat_report:
            sk = [v["unit_id"] for v in family_compat_report.get("uv_incompatible") or []]
            gap = [f"{v['unit_id']}({','.join(v['missing_slots'])})" for v in family_compat_report.get("addon_slot_gap") or []]
            if gap:
                print(f"FAMILY_ADDON_GAP_FILLED: {', '.join(gap)}")
            if sk:
                print(f"FAMILY_UV_INCOMPATIBLE_SKIPPED: {', '.join(sk)}")

    write_skin_blk(
        str(skin_dir), unit_id,
        tex_prefixes=tex_prefixes,
        vehicle_type=vtype,
        include_dmg=(is_air and args.include_dmg),
        albedo_suffix=tpl_info.get("albedo_suffix", "auto") if is_air else "c",
        replace_pairs=replace_pairs,
        clean_air_detail=clean_air,
        use_camo_param=use_camo_param,
        block_type="both" if use_set_tex else "replace_tex",
        extra_unit_blks=extra_unit_blks,
    )

    # Hygiene guard: verify zero PNG files inside deployed UserSkins directory
    stray_pngs = list(skin_dir.glob("*.png"))
    if stray_pngs:
        for sp in stray_pngs:
            sp.unlink()
        if not args.brief:
            print(f"CLEANED {len(stray_pngs)} stray PNGs from UserSkins directory.")

    # P1-3: Static pre-deploy verification + workspace delivery_receipt.json + optional WT Live release .zip
    verify_res = verify_skin_delivery(str(skin_dir), strict_case=True)
    zip_res = None
    if verify_res["verdict"] == "pass" and args.pack_wtlive:
        out_zip = args.zip_out or str(work_dir / "releases" / f"{skin_name}_wtlive.zip")
        zip_res = pack_wtlive_zip(
            str(skin_dir), out_zip,
            skin_name=skin_name, unit_id=unit_id,
            style=manifest.get("style"), pbr_preset=pbr_preset_name,
        )

    receipt_path = final_dir / "delivery_receipt.json"
    receipt_data = {
        "schema_version": "1.0",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "unit_id": unit_id,
        "skin_name": skin_name,
        "vehicle_type": vtype,
        "style": manifest.get("style"),
        "pbr_preset": pbr_preset_name,
        "revision": rev_info["rev_id"] if rev_info else None,
        "spec_sha256": sha256_file(str(spec_path)),
        "skin_dir": str(skin_dir),
        "family_compatibility": family_compat_report,
        "verification": verify_res,
        "wtlive_zip": zip_res,
    }
    receipt_path.write_text(json.dumps(receipt_data, ensure_ascii=False, indent=2), encoding="utf-8")

    if verify_res["verdict"] != "pass":
        raise SystemExit(f"ERROR: Post-deploy static verification FAILED: {verify_res['errors']} (see {receipt_path})")

    deployed_cnt = sum(1 for f in skin_dir.iterdir() if f.is_file())
    if args.brief:
        _emit_brief_receipt(
            True, deployed_dir=skin_dir, deployed_files=deployed_cnt,
            verify_res=verify_res, receipt_path=receipt_path, zip_res=zip_res,
        )
    else:
        print(f"DEPLOY_VERIFIED [PASS]: {skin_dir} ({deployed_cnt} files, receipt={receipt_path.name}; press Alt+F9 in War Thunder hangar)")
        if zip_res:
            print(f"WTLIVE_ZIP_READY: {zip_res['zip_path']} ({zip_res['zip_size_bytes']//1024} KB, {zip_res['files_packed']} files)")


if __name__ == "__main__":
    main()
