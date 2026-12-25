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


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wt_env import resolve_env
    from wt_skin_toolkit import (
        apply_3d_ao_and_edge,
        build_normal_dds_from_preset,
        extract_aircraft_panel_lines,
        extract_micro_detail,
        generate_aircraft_store_textures,
        generate_ground_accessory_textures,
        get_pbr_preset,
        isolate_decal_layers,
        load_design_blueprint,
        load_gray,
        load_rgb,
        write_dx9_dds,
        write_skin_blk,
    )

    ap = argparse.ArgumentParser(description="Declarative War Thunder multi-zone PBR compositor & DX9 deployer.")
    ap.add_argument("--spec", required=True, help="Path to skin_spec.json")
    ap.add_argument("--bake-dir", default=None, help="Optional bake directory (defaults to prep bake_dir/spec_<skin_name>)")
    ap.add_argument("--final-dir", default=None, help="Optional workspace final_png directory")
    ap.add_argument("--render-dir", default=None, help="Optional 6-view preview render output directory")
    ap.add_argument("--render-preview", action="store_true", help="Automatically render 6-view GPU preview after compositing")
    ap.add_argument("--closeup", default=None, help="Optional ortho closeup zones: 'auto' (all decal zones), 'all', or comma-separated zone names")
    ap.add_argument("--ruler", action="store_true", help="Overlay metric coordinate ruler grid & safe_zones on closeups")
    ap.add_argument("--skip-qc", action="store_true", help="Skip automatic 3D quantitative integrity QC (qc_wt_skin.py)")
    ap.add_argument("--samples", type=int, default=48, help="Cycles samples for 6-view preview render")
    ap.add_argument("--deploy", action="store_true", help="Export final DX9 .dds & .blk into War Thunder UserSkins (only after preview approval)")
    ap.add_argument("--skin-dir", default=None, help="Optional explicit deployment directory (defaults to UserSkins/<skin_name>)")
    ap.add_argument("--include-dmg", action="store_true", help="Air only: also write _dmg.dds copies")
    ap.add_argument("--game-dir", default=None)
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--blender-exe", default=None)
    args = ap.parse_args()

    spec_path = Path(args.spec).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    prof = json.loads(Path(spec["profile_path"]).read_text(encoding="utf-8-sig"))

    inferred_work = args.work_dir or str(Path(prof["gltf_path"]).resolve().parent.parent.parent)
    env = resolve_env(game_dir=args.game_dir, work_dir=inferred_work, blender_exe=args.blender_exe)
    work_dir = Path(env["work_dir"])
    unit_id = prof["unit_id"]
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
        str(work_dir / "raw_textures" / unit_id),
        str(Path(prof["gltf_path"]).parent),
    ]

    # Group baked decals by target part
    decals_by_target = {}
    for d in manifest.get("decals") or []:
        decals_by_target.setdefault(d["target"], []).append(d)

    composed_parts = {}
    decal_report = {}

    for role, pinfo in manifest["parts"].items():
        w, h = int(pinfo["size"][0]), int(pinfo["size"][1])
        prefix = pinfo["prefix"]
        suf = pinfo.get("albedo_suffix", "c")

        base_c = load_rgb(pinfo["base_c"], (w, h))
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
        part_decals = decals_by_target.get(role, [])
        if part_decals:
            layer_inputs = []
            decal_cols = {}
            for d in part_decals:
                dc = load_rgb(d["baked_c"], (w, h))
                dm = load_gray(d["baked_m"], (w, h))
                decal_cols[d["id"]] = dc
                layer_inputs.append({
                    "id": d["id"],
                    "zone": d["zone"],
                    "mask": dm,
                    "z_order": d["z_order"],
                    "allow_uv_conflict": d.get("allow_uv_conflict", False),
                    "allow_lr_mirror": d.get("allow_lr_mirror", False),
                })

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
            for d in sorted(part_decals, key=lambda x: (int(x["z_order"]), x["index"])):
                m_iso = iso_map[d["id"]][:, :, None]
                col = col * (1.0 - m_iso) + decal_cols[d["id"]] * m_iso

        # Extract raw rivets / aviation panel lines & wood mask
        raw_c_path = _find_raw_texture(raw_search, prefix, kind=suf)
        raw_n_path = _find_raw_texture(raw_search, prefix, kind="n_normal")
        raw_mr_path = _find_raw_texture(raw_search, prefix, kind="n_metal_rough")

        wood_msk = None
        if raw_c_path:
            raw_c_rgb = load_rgb(raw_c_path, (w, h))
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

        # Preserve native aircraft landing gear bays & exhaust nozzles inside air_mech_protect
        if is_air and mech_prot is not None and raw_c_rgb is not None:
            mp3 = np.clip(mech_prot, 0.0, 1.0)[:, :, None]
            final_rgb = final_rgb * (1.0 - mp3) + raw_c_rgb * mp3

        out_png = final_dir / f"{prefix}_{suf}.png"
        Image.fromarray(np.clip(final_rgb * 255.0, 0, 255).astype(np.uint8), "RGB").save(str(out_png))
        print(f"COMPOSED PREVIEW PNG: {out_png.name} ({w}x{h})")

        composed_parts[role] = {
            "prefix": prefix,
            "suffix": suf,
            "size": (w, h),
            "rgb": final_rgb,
            "art_union": art_union,
            "accent_msk": accent_msk,
            "dark_msk": dark_msk,
            "metal_msk": metal_msk,
            "hub_msk": hub_msk,
            "rubber_msk": rubber_msk,
            "wood_msk": wood_msk,
            "edge_w": edge_w,
            "mech_prot": mech_prot,
            "raw_n_path": raw_n_path,
            "raw_mr_path": raw_mr_path,
            "preview_png": str(out_png),
        }

    # Emit compose_report.json with per-decal retention diagnostics
    report = {
        "unit_id": unit_id,
        "skin_name": skin_name,
        "vehicle_type": vtype,
        "pbr_preset": pbr_preset_name,
        "final_dir": str(final_dir),
        "deployed": bool(args.deploy),
        "decal_isolation_stats": decal_report,
    }
    report_path = final_dir / "compose_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if decal_report:
        print("=== Decal UV-Isolation Summary ===")
        for did, st in decal_report.items():
            warn = f"  [WARN: {st['warning']}]" if st.get("warning") else "  [OK]"
            print(f"  {did:24s} | zone={st['zone']:14s} | kept={st['retained_pct']:5.1f}% ({st['isolated_px']}/{st['raw_px']} px){warn}")

    # Automatic P1 3D Quantitative Integrity & Notch Auto-QC (qc_wt_skin.py)
    qc_report = None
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
            if args.blender_exe:
                qc_cmd.extend(["--blender-exe", args.blender_exe])
            qres = subprocess.run(qc_cmd, check=False)
            if qres.returncode == 0 and qc_out.is_file():
                qc_report = json.loads(qc_out.read_text(encoding="utf-8"))

    # Optional automatic 6-view preview render (Stage C) + P2 ortho closeups/ruler
    if args.render_preview:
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
            "--out-blend", str(render_dir / f"{skin_name}_inspect.blend"),
            "--label-prefix", skin_name,
            "--samples", str(args.samples),
        ]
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
        print(f"RENDERING 6-VIEW PREVIEW -> {render_dir}")
        res = subprocess.run(r_cmd, check=False)
        if res.returncode != 0:
            raise SystemExit(f"ERROR: render_wt_6view.py failed with code {res.returncode}")
        print(f"PREVIEW_6VIEW_READY: {render_dir / f'{unit_id}_6view.png'}")

    # Strict Preview-Before-Deploy Gate
    if not args.deploy:
        print(f"PREVIEW_ONLY_COMPLETE (UserSkins untouched). Pass --deploy after confirming 6-view preview.")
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
        write_dx9_dds(cp["rgb"], str(skin_dir / out_c), vehicle_type=vtype)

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
            )
            if from_pref == pref:
                tex_prefixes.append(pref)
            else:
                replace_pairs.append((f"{from_pref}_{suf}*", out_c))
                replace_pairs.append((f"{tpl_info.get('normal_from_prefix') or from_pref}_n*", out_n))
            if is_air and args.include_dmg:
                out_c_dmg = f"{pref}_{suf}_dmg.dds"
                out_n_dmg = f"{pref}_n_dmg.dds"
                write_dx9_dds(cp["rgb"], str(skin_dir / out_c_dmg), vehicle_type="air")
                import shutil
                shutil.copy2(str(skin_dir / out_n), str(skin_dir / out_n_dmg))
                if from_pref != pref:
                    replace_pairs.append((f"{from_pref}_{suf}_dmg*", out_c_dmg))
                    replace_pairs.append((f"{from_pref}_n_dmg*", out_n_dmg))
        else:
            replace_pairs.append((f"{from_pref}_{suf}*", out_c))

    # Coordinate external stores (air) or accessories + camo tile fallback (ground)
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
    else:
        accs = list(tpl_info.get("ground_accessory_prefixes") or [])
        for ak in (prof.get("ground_accessory_groups") or {}).keys():
            if ak not in accs:
                accs.append(ak)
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
    write_skin_blk(
        str(skin_dir), unit_id,
        tex_prefixes=tex_prefixes,
        vehicle_type=vtype,
        include_dmg=(is_air and args.include_dmg),
        albedo_suffix=tpl_info.get("albedo_suffix", "auto") if is_air else "c",
        replace_pairs=replace_pairs,
        clean_air_detail=(is_air and pbr_preset_name in ("air_itasha_silk", "gloss_porcelain", "gloss_metallic", "candy_clearcoat", "ceramic_pastel")),
        use_camo_param=use_camo_param,
        block_type="both" if use_set_tex else "replace_tex",
    )

    # Hygiene guard: verify zero PNG files inside deployed UserSkins directory
    stray_pngs = list(skin_dir.glob("*.png"))
    if stray_pngs:
        for sp in stray_pngs:
            sp.unlink()
        print(f"CLEANED {len(stray_pngs)} stray PNGs from UserSkins directory.")

    print(f"DEPLOY_COMPLETE: {skin_dir} (press Alt+F9 in War Thunder hangar to hot-reload)")


if __name__ == "__main__":
    main()
