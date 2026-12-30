"""
Arachne 0.4.0 <-> wt-custom-skin Bilateral CLI/MCP Workflow Bridge (Scheme 2).
Licensed under the Apache License, Version 2.0.

Provides zero-invasion bilateral orchestration commands aligned with the
Arachne War Thunder Livery Workflow:
  - `status`: Discover local Arachne CLI, data dir, installed plugins, and projects.
  - `stage-plugin`: Pack & validate `wt-custom-skin.arcplugin` and stage it into an Arachne data dir.
  - `size-plan`: Compute exact Arachne `2x (max long edge 4096)` resolution plans for unpacked vehicle textures.
  - `audit-delivery`: Verify triple parity (UserSkins dir vs project-side copy vs release .zip) with SHA-256.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parents[1] / "skills" / "wt-custom-skin" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import wt_env
import wt_skin_toolkit as tk


def find_arachne_cli(override=None):
    if override and os.path.isfile(override):
        return override
    found = shutil.which("arachne") or shutil.which("arachne.exe")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    roots_json = Path(local_app) / "Arachne" / "Workbench" / "install-roots.json"
    if roots_json.is_file():
        try:
            roots = json.loads(roots_json.read_text(encoding="utf-8-sig"))
            for r in roots:
                if isinstance(r, str):
                    cand = Path(r) / "bin" / "arachne.exe"
                    if cand.is_file():
                        return str(cand)
        except Exception:
            pass
    return ""


def default_arachne_data_dir(override=None):
    if override:
        return override
    env_d = os.environ.get("ARACHNE_DATA_DIR")
    if env_d:
        return env_d
    local_app = os.environ.get("LOCALAPPDATA", "")
    return str(Path(local_app) / "Arachne" / "Workbench" / "data")


def _run_cli_json(cli, args, timeout=30):
    proc = subprocess.run([cli, *args], capture_output=True, text=True, timeout=timeout)
    raw = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        data = {"raw_stdout": (proc.stdout or "").strip(), "raw_stderr": (proc.stderr or "").strip()}
    return proc.returncode, data


def cmd_status(args):
    cli = find_arachne_cli(args.arachne_cli)
    data_dir = default_arachne_data_dir(args.data_dir)
    env = wt_env.resolve_env()
    res = {
        "arachne_cli": cli,
        "arachne_data_dir": data_dir,
        "wtcs_env": {
            "game_dir": env["game_dir"],
            "blender_exe": env["blender_exe"],
            "blender_python": env["blender_python"],
            "wt_unpack_exe": env["wt_unpack_exe"],
        },
    }
    if cli:
        rc_p, proj = _run_cli_json(cli, ["--data-dir", data_dir, "project", "list", "--json"])
        rc_c, caps = _run_cli_json(cli, ["--data-dir", data_dir, "plugin", "capabilities", "--json"])
        res["projects_count"] = len(proj.get("projects") or []) if rc_p == 0 else -1
        res["projects"] = [
            {"id": p.get("id"), "name": p.get("name"), "revision": p.get("revision")}
            for p in (proj.get("projects") or [])
        ]
        res["host"] = caps.get("host") if rc_c == 0 else None
        wt_plugins = [
            {"id": p.get("id"), "enabled": p.get("enabled"), "version": p.get("version")}
            for p in (caps.get("plugins") or [])
            if any(k in str(p.get("id", "")) for k in ("wt-", "wt-custom-skin"))
        ]
        res["wt_plugins"] = wt_plugins
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_stage_plugin(args):
    cli = find_arachne_cli(args.arachne_cli)
    if not cli:
        raise FileNotFoundError("arachne CLI not found. Pass --arachne-cli <path>.")
    data_dir = default_arachne_data_dir(args.data_dir)
    pkg_dir = str(HERE / "pkg")
    out_arc = args.out or str(Path(data_dir).parent / "wt-custom-skin.arcplugin")
    os.makedirs(os.path.dirname(os.path.abspath(out_arc)), exist_ok=True)
    if os.path.isfile(out_arc):
        os.remove(out_arc)

    rc_pk, pk = _run_cli_json(cli, ["plugin", "pack", pkg_dir, "--output", out_arc])
    if rc_pk != 0 or not pk.get("passed"):
        raise RuntimeError(f"pack failed: {pk}")
    rc_vl, vl = _run_cli_json(cli, ["plugin", "validate", out_arc])
    if rc_vl != 0 or not vl.get("passed"):
        raise RuntimeError(f"validate failed: {vl}")

    install_res = None
    if args.install:
        rc_in, install_res = _run_cli_json(cli, ["--data-dir", data_dir, "plugin", "install", out_arc])
    print(json.dumps({
        "ok": True,
        "arcplugin": out_arc,
        "hash": pk.get("hash"),
        "bytes": pk.get("bytes"),
        "validated": True,
        "staged_install": install_res,
        "next_step": "在 Arachne 桌面端进入「设置 → 插件与工具」确认信任并启用「战雷3D痛涂引擎」。" if args.install else "运行 arachne plugin install <arcplugin> 暂存安装。",
    }, ensure_ascii=False, indent=2))


def cmd_size_plan(args):
    from PIL import Image

    src_dir = Path(args.textures_dir)
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Textures directory not found: {src_dir}")
    rows = []
    for fn in sorted(os.listdir(src_dir)):
        if not fn.lower().endswith((".png", ".tga", ".dds")):
            continue
        fp = src_dir / fn
        try:
            with Image.open(fp) as im:
                ow, oh = im.size
        except Exception:
            continue
        tw, th = tk.resolve_arachne_target_size(ow, oh, max_long_edge=args.max_edge)
        rows.append({"file": fn, "orig": [ow, oh], "target": [tw, th], "scale_x": round(tw / ow, 2)})
    print(json.dumps({"policy": f"2x_capped_{args.max_edge}", "count": len(rows), "textures": rows}, ensure_ascii=False, indent=2))


def cmd_audit_delivery(args):
    primary = tk.verify_skin_delivery(args.userskins_dir, strict_case=True, unit_id=args.unit_id)
    report = {
        "userskins": {"verdict": primary["verdict"], "errors": primary["errors"], "warnings": primary["warnings"], "files": len(primary["sha256_manifest"])},
        "archive_copy": None,
        "zip_package": None,
        "triple_parity_ok": (primary["verdict"] == "pass"),
    }
    base_map = {os.path.basename(k): v["sha256"] for k, v in (primary["sha256_manifest"] or {}).items()}

    def _compare(label, target_path):
        r = tk.verify_skin_delivery(target_path, strict_case=True, unit_id=args.unit_id)
        tmap = {os.path.basename(k): v["sha256"] for k, v in (r["sha256_manifest"] or {}).items()}
        only_base = sorted(set(base_map) - set(tmap))
        only_other = sorted(set(tmap) - set(base_map))
        mismatches = sorted(k for k in (set(base_map) & set(tmap)) if base_map[k] != tmap[k])
        ok = (r["verdict"] == "pass" and not only_base and not only_other and not mismatches)
        report[label] = {
            "verdict": r["verdict"],
            "parity_ok": ok,
            "only_in_userskins": only_base,
            "only_in_target": only_other,
            "sha256_mismatch": mismatches,
            "errors": r["errors"],
        }
        if not ok:
            report["triple_parity_ok"] = False

    if args.archive_dir:
        _compare("archive_copy", args.archive_dir)
    if args.zip_path:
        _compare("zip_package", args.zip_path)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["triple_parity_ok"]:
        raise SystemExit(1)


def main():
    ap = argparse.ArgumentParser(description="Arachne 0.4.0 <-> wt-custom-skin bilateral workflow bridge.")
    ap.add_argument("--arachne-cli", default=None)
    ap.add_argument("--data-dir", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Inspect Arachne CLI, projects, wt plugins, and wt-custom-skin environment")

    sp = sub.add_parser("stage-plugin", help="Pack, validate, and optionally stage wt-custom-skin.arcplugin")
    sp.add_argument("--out", default=None)
    sp.add_argument("--install", action="store_true", help="Stage plugin into Arachne data-dir via arachne plugin install")

    ss = sub.add_parser("size-plan", help="Compute Arachne 2x (max 4096) target texture dimensions")
    ss.add_argument("textures_dir")
    ss.add_argument("--max-edge", type=int, default=4096)

    sa = sub.add_parser("audit-delivery", help="Verify triple parity (UserSkins dir + archive copy + ZIP)")
    sa.add_argument("--userskins-dir", required=True)
    sa.add_argument("--archive-dir", default=None)
    sa.add_argument("--zip-path", default=None)
    sa.add_argument("--unit-id", default=None)

    args = ap.parse_args()
    if args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "stage-plugin":
        cmd_stage_plugin(args)
    elif args.cmd == "size-plan":
        cmd_size_plan(args)
    elif args.cmd == "audit-delivery":
        cmd_audit_delivery(args)


if __name__ == "__main__":
    main()
