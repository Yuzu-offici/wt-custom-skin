"""
War Thunder Custom Skin Environment Resolver & Doctor (wt_env.py).
Resolves War Thunder installation, Blender 4.x executable + bundled Python,
wt-unpack binary, and working directory without hardcoded user paths.

Resolution priority:
  1. Explicit CLI/function overrides
  2. Environment variables: WT_GAME_DIR, WT_WORK_DIR, WT_BLENDER_EXE, WT_UNPACK_EXE
  3. Local config.json (plugin root or ~/.gemini/config/wt-custom-skin.json)
  4. Automatic OS discovery (Windows Steam registry + libraryfolders.vdf, Program Files, PATH)
"""

import argparse
import glob
import json
import os
import re
import shutil
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
USER_CFG_PATHS = [
    PLUGIN_ROOT / "config.json",
    Path.home() / ".gemini" / "config" / "wt-custom-skin.json",
]

TOOL_LINKS = {
    "wt_unpack": "https://github.com/klensy/wt-tools or https://github.com/WarThunder-OpenSource/wt-unpack (wt-unpack releases)",
    "blender": "https://www.blender.org/download/lts/4-2/",
    "dsh_blender": "https://github.com/sixtysevenlf/dsh-blender-plugin (optional GPU MCP bridge)",
}


def _load_json_config():
    merged = {}
    for p in reversed(USER_CFG_PATHS):
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    merged.update({k: v for k, v in data.items() if v})
            except Exception:
                pass
    return merged


def _discover_steam_libraries_windows():
    libs = []
    steam_roots = []
    if sys.platform == "win32":
        try:
            import winreg
            for hive, sub in [
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
            ]:
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        val, _ = winreg.QueryValueEx(k, "SteamPath")
                        if val:
                            steam_roots.append(Path(val))
                except OSError:
                    pass
        except ImportError:
            pass

    for drive in ("C", "D", "E", "F", "G"):
        for rel in (
            r"Program Files (x86)\Steam",
            r"Program Files\Steam",
            r"SteamLibrary",
            r"Steam",
        ):
            cand = Path(f"{drive}:\\{rel}")
            if cand.exists():
                steam_roots.append(cand)

    seen = set()
    for root in steam_roots:
        r_str = str(root.resolve()).lower()
        if r_str in seen:
            continue
        seen.add(r_str)
        libs.append(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            try:
                txt = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    p = Path(m.group(1).replace("\\\\", "\\"))
                    if p.exists() and str(p.resolve()).lower() not in seen:
                        seen.add(str(p.resolve()).lower())
                        libs.append(p)
            except Exception:
                pass
    return libs


def discover_game_dir():
    if sys.platform == "win32":
        for lib in _discover_steam_libraries_windows():
            wt = lib / "steamapps" / "common" / "War Thunder"
            if (wt / "content").is_dir():
                return str(wt)
        for drive in ("C", "D", "E", "F"):
            wt = Path(f"{drive}:\\War Thunder")
            if (wt / "content").is_dir():
                return str(wt)
    elif sys.platform == "darwin":
        mac_wt = Path("/Applications/WarThunderLauncher.app/Contents/WarThunder.app/Contents/Resources/game")
        if mac_wt.is_dir():
            return str(mac_wt)
    else:
        for base in [
            Path.home() / ".local/share/Steam/steamapps/common/War Thunder",
            Path.home() / ".steam/steam/steamapps/common/War Thunder",
        ]:
            if (base / "content").is_dir():
                return str(base)
    return ""


def discover_blender_exe(work_dir=""):
    found = shutil.which("blender")
    if found:
        return found
    candidates = []
    if work_dir:
        candidates.extend(glob.glob(os.path.join(work_dir, "tools", "blender*", "blender.exe")))
        candidates.extend(glob.glob(os.path.join(work_dir, "tools", "blender*", "blender")))
    if sys.platform == "win32":
        for base in (r"C:\Program Files\Blender Foundation", r"D:\Program Files\Blender Foundation"):
            candidates.extend(sorted(glob.glob(os.path.join(base, "Blender 4.*", "blender.exe")), reverse=True))
            candidates.extend(sorted(glob.glob(os.path.join(base, "Blender*", "blender.exe")), reverse=True))
    elif sys.platform == "darwin":
        candidates.append("/Applications/Blender.app/Contents/MacOS/Blender")
    for c in candidates:
        if os.path.isfile(c):
            return c
    return ""


def discover_blender_python(blender_exe):
    if not blender_exe or not os.path.isfile(blender_exe):
        return sys.executable
    bdir = Path(blender_exe).parent
    patterns = [
        str(bdir / "4.*" / "python" / "bin" / "python.exe"),
        str(bdir / "*" / "python" / "bin" / "python.exe"),
        str(bdir / "4.*" / "python" / "bin" / "python3*"),
        str(bdir.parent / "Resources" / "4.*" / "python" / "bin" / "python3*"),
    ]
    for pat in patterns:
        matches = sorted(glob.glob(pat), reverse=True)
        for m in matches:
            if os.path.isfile(m) and not m.endswith(".dll"):
                return m
    return sys.executable


def discover_wt_unpack(work_dir=""):
    for name in ("wt-unpack", "wt-unpack.exe"):
        found = shutil.which(name)
        if found:
            return found
    search_roots = []
    if work_dir:
        search_roots.append(Path(work_dir) / "tools")
    search_roots.append(PLUGIN_ROOT / "tools")
    for root in search_roots:
        if root.is_dir():
            for p in root.rglob("wt-unpack*"):
                if p.is_file() and p.name.lower() in ("wt-unpack", "wt-unpack.exe"):
                    return str(p)
    return ""


def resolve_env(game_dir=None, work_dir=None, blender_exe=None, wt_unpack_exe=None):
    cfg = _load_json_config()

    wdir = (
        work_dir
        or os.environ.get("WT_WORK_DIR")
        or cfg.get("work_dir")
        or str(Path.cwd() / "wt_skin_workspace")
    )
    gdir = (
        game_dir
        or os.environ.get("WT_GAME_DIR")
        or cfg.get("game_dir")
        or discover_game_dir()
    )
    bexe = (
        blender_exe
        or os.environ.get("WT_BLENDER_EXE")
        or os.environ.get("DSH_BLENDER_EXE")
        or cfg.get("blender_exe")
        or discover_blender_exe(wdir)
    )
    uexe = (
        wt_unpack_exe
        or os.environ.get("WT_UNPACK_EXE")
        or cfg.get("wt_unpack_exe")
        or discover_wt_unpack(wdir)
    )
    bpy_exe = discover_blender_python(bexe)
    userskins = str(Path(gdir) / "UserSkins") if gdir else ""

    return {
        "game_dir": gdir,
        "userskins_dir": userskins,
        "work_dir": wdir,
        "blender_exe": bexe,
        "blender_python": bpy_exe,
        "wt_unpack_exe": uexe,
        "default_livery_style": cfg.get("default_livery_style", "itasha_clean"),
        "default_pbr_preset": cfg.get("default_pbr_preset", "gloss_porcelain"),
        "default_vehicle_type": cfg.get("default_vehicle_type", "ground"),
    }


def run_doctor(env_dict, as_json=False):
    checks = {
        "game_dir": bool(env_dict["game_dir"] and os.path.isdir(os.path.join(env_dict["game_dir"], "content"))),
        "blender_exe": bool(env_dict["blender_exe"] and os.path.isfile(env_dict["blender_exe"])),
        "wt_unpack_exe": bool(env_dict["wt_unpack_exe"] and os.path.isfile(env_dict["wt_unpack_exe"])),
    }
    missing = [k for k, ok in checks.items() if not ok]
    verdict = "pass" if not missing else ("degraded" if checks["blender_exe"] else "fail")
    report = {
        "verdict": verdict,
        "checks": checks,
        "resolved": env_dict,
        "download_hints": {k: TOOL_LINKS.get(k.replace("_exe", ""), "") for k in missing if k != "game_dir"},
    }
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"WT-CUSTOM-SKIN DOCTOR :: verdict={verdict}")
        for k, v in env_dict.items():
            mark = "OK" if checks.get(k, True) else "MISSING"
            print(f"  [{mark:7s}] {k:20s} = {v or '(not found)'}")
        if missing:
            print("Missing dependencies:")
            for k in missing:
                hint = TOOL_LINKS.get(k.replace("_exe", ""), "Set WT_GAME_DIR or config.json")
                print(f"  - {k}: {hint}")
    return 0 if verdict == "pass" else 1


def main():
    ap = argparse.ArgumentParser(description="Resolve War Thunder custom skin toolchain environment.")
    ap.add_argument("--doctor", action="store_true", help="Run environment health check")
    ap.add_argument("--json", action="store_true", help="Output JSON")
    ap.add_argument("--game-dir", default=None)
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--blender-exe", default=None)
    ap.add_argument("--wt-unpack-exe", default=None)
    args = ap.parse_args()

    env = resolve_env(args.game_dir, args.work_dir, args.blender_exe, args.wt_unpack_exe)
    if args.doctor:
        raise SystemExit(run_doctor(env, as_json=args.json))
    print(json.dumps(env, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
