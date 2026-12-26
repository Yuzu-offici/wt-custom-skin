"""
War Thunder Bilingual Vehicle Unit Lookup & Model Resolver (wt_unit_lookup.py).
Pure Python + wt-unpack implementation (Apache-2.0 License).

Resolves Chinese / English display names or partial IDs (e.g. "苏-39", "Su-39",
"96B", "T-80UD", "M1A1 HC", "大和") directly from the local War Thunder client's
`lang.vromfs.bin` (`lang/units.csv`), `char.vromfs.bin` (`config/unittags.blk`),
and `aces.vromfs.bin` (`gamedata/.../<unit>.blk`) into exact internal `unit_id`,
top-level DynModel name, nation, vehicle category, and local UserSkins template paths.
"""

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import wt_env


_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\ufeff\u00a0]")
# Strip leading nation icons / decorative glyphs commonly prefixed in War Thunder shop names
_LEADING_GLYPH_RE = re.compile(r"^[\W_]+", flags=re.UNICODE)
_ALNUM_RE = re.compile(r"[^\w\u4e00-\u9fff]+", flags=re.UNICODE)

_TYPE_MAP = {
    "aircraft": "air",
    "helicopter": "heli",
    "tank": "ground",
    "ship": "ship",
    "boat": "ship",
}

_ACES_SUBDIRS = {
    "air": ("gamedata/flightmodels",),
    "heli": ("gamedata/flightmodels",),
    "ground": ("gamedata/units/tankmodels",),
    "ship": ("gamedata/units/ships",),
}
_ALL_ACES_SUBDIRS = (
    "gamedata/flightmodels",
    "gamedata/units/tankmodels",
    "gamedata/units/ships",
)


def _clean_display(text):
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    s = _ZERO_WIDTH_RE.sub("", s).strip()
    # Keep leading '(' if it's part of a real designation, otherwise trim decorative prefix symbols
    while s and not (s[0].isalnum() or "\u4e00" <= s[0] <= "\u9fff" or s[0] == "("):
        s = s[1:].strip()
    # Strip enclosing 【...】 sometimes used in HChinese
    if s.startswith("【") and s.endswith("】") and len(s) > 2:
        s = s[1:-1].strip()
    return s


def _norm_key(text):
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).lower()
    s = _ZERO_WIDTH_RE.sub("", s)
    return _ALNUM_RE.sub("", s).replace("_", "")


def _run_wt_unpack_cat(wt_unpack_exe, vromfs_path, inner_path, timeout=30):
    target = f"{vromfs_path}:{inner_path}"
    proc = subprocess.run(
        [wt_unpack_exe, "cat", target],
        capture_output=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def _parse_shop_blk(text):
    """
    Parse config/shop.blk to obtain authoritative tech-tree nation membership (`in_shop=True`)
    for every playable ground, air, helicopter, and naval unit.
    """
    shop_map = {}
    if not text:
        return shop_map
    cur_nation = ""
    depth = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("//"):
            continue
        if depth == 0:
            m = re.match(r'^country_([A-Za-z0-9_]+)\s*\{$', line)
            if m:
                cur_nation = m.group(1).lower()
                depth = 1
            continue
        # Inside country_<nation>: unit blocks sit at depth 3 (range -> unit) or depth 4 (folder/group -> unit)
        m_blk = re.match(r'^"?([A-Za-z0-9_\-\.]+)"?\s*\{$', line)
        if m_blk and cur_nation:
            name = m_blk.group(1)
            if depth >= 3 and name not in ("range", "army", "aviation", "helicopters", "ships", "boats", "fleet"):
                if not name.endswith("_group"):
                    shop_map[name] = cur_nation
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            depth = 0
            cur_nation = ""
    return shop_map


def _parse_unittags_blk(text):
    """
    Parse top-level blocks in config/unittags.blk:
      <unit_id>{
        type:t="aircraft"
        country:t="country_ussr"
        ...
      }
    """
    meta = {}
    if not text:
        return meta
    cur_unit = None
    depth = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("//"):
            continue
        if depth == 0:
            m = re.match(r'^"?([A-Za-z0-9_\-\.]+)"?\s*\{$', line)
            if m:
                cur_unit = m.group(1)
                meta[cur_unit] = {"raw_type": "", "type": "unknown", "nation": "", "hangar_place": ""}
                depth = 1
            continue
        if depth == 1 and cur_unit:
            m_type = re.match(r'^type:t="([^"]+)"', line)
            if m_type:
                rt = m_type.group(1).lower()
                meta[cur_unit]["raw_type"] = rt
                meta[cur_unit]["type"] = _TYPE_MAP.get(rt, rt)
            m_nat = re.match(r'^(?:country|operatorCountry):t="([^"]+)"', line)
            if m_nat and not meta[cur_unit]["nation"]:
                nat = m_nat.group(1).lower()
                if nat.startswith("country_"):
                    nat = nat[len("country_"):]
                meta[cur_unit]["nation"] = nat
            m_hp = re.match(r'^hangar_place:t="([^"]+)"', line)
            if m_hp:
                meta[cur_unit]["hangar_place"] = m_hp.group(1).lower()
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            depth = 0
            cur_unit = None
    return meta


def _parse_units_csv(text):
    """
    Parse lang/units.csv (semicolon-delimited) into a dict:
      unit_id -> {"en": [...], "zh": [...], "ru": [...], "shop_en": str, "shop_zh": str}
    """
    units = {}
    if not text:
        return units
    reader = csv.reader(io.StringIO(text), delimiter=";", quotechar='"')
    header = next(reader, None)
    if not header:
        return units
    col_map = {}
    for idx, col in enumerate(header):
        c = col.strip().strip("<>").lower()
        if c == "english":
            col_map["en"] = idx
        elif c == "chinese":
            col_map["zh"] = idx
        elif c == "tchinese":
            col_map["tzh"] = idx
        elif c == "hchinese":
            col_map["hzh"] = idx
        elif c == "russian":
            col_map["ru"] = idx

    en_i = col_map.get("en", 1)
    zh_cols = [col_map[k] for k in ("zh", "tzh", "hzh") if k in col_map]
    ru_i = col_map.get("ru")

    suffix_re = re.compile(r"^(.+?)_(shop|0|1|2)$")

    def _add_unique(lst, val):
        if val and val not in lst:
            lst.append(val)

    for row in reader:
        if not row or len(row) <= en_i:
            continue
        raw_key = row[0].strip()
        if "/" in raw_key:
            # Skip non-player mission/ship generic labels like "ships/uss_cv_immortal_0"
            continue
        m = suffix_re.match(raw_key)
        if not m:
            continue
        uid, kind = m.group(1), m.group(2)
        rec = units.get(uid)
        if rec is None:
            rec = {"en": [], "zh": [], "ru": [], "shop_en": "", "shop_zh": ""}
            units[uid] = rec

        en_val = _clean_display(row[en_i]) if en_i < len(row) else ""
        if en_val:
            _add_unique(rec["en"], en_val)
            if kind == "shop" and not rec["shop_en"]:
                rec["shop_en"] = en_val
            elif kind == "0" and not rec["shop_en"]:
                rec["shop_en"] = en_val

        for ci in zh_cols:
            if ci < len(row):
                zv = _clean_display(row[ci])
                if zv:
                    _add_unique(rec["zh"], zv)
                    if kind == "shop" and not rec["shop_zh"] and ci == zh_cols[0]:
                        rec["shop_zh"] = zv
                    elif kind == "0" and not rec["shop_zh"] and ci == zh_cols[0]:
                        rec["shop_zh"] = zv

        if ru_i is not None and ru_i < len(row):
            rv = _clean_display(row[ru_i])
            if rv:
                _add_unique(rec["ru"], rv)
    return units


def _infer_nation_from_id(uid):
    u = uid.lower()
    prefixes = (
        ("ussr_", "ussr"), ("us_", "usa"), ("usa_", "usa"), ("germ_", "germany"),
        ("uk_", "britain"), ("jp_", "japan"), ("cn_", "china"), ("it_", "italy"),
        ("fr_", "france"), ("sw_", "sweden"), ("il_", "israel"),
    )
    for pre, nat in prefixes:
        if u.startswith(pre):
            return nat
    return ""


def _cache_fingerprint(game_dir):
    sig = {}
    for fn in ("lang.vromfs.bin", "char.vromfs.bin"):
        p = os.path.join(game_dir, fn)
        if os.path.isfile(p):
            st = os.stat(p)
            sig[fn] = [int(st.st_mtime), int(st.st_size)]
    return sig


def build_or_load_index(game_dir=None, wt_unpack_exe=None, cache_path=None, force=False):
    env = wt_env.resolve_env(game_dir=game_dir, wt_unpack_exe=wt_unpack_exe)
    gdir = env["game_dir"]
    uexe = env["wt_unpack_exe"]
    if not gdir or not os.path.isfile(os.path.join(gdir, "lang.vromfs.bin")):
        raise FileNotFoundError(f"lang.vromfs.bin not found under game_dir={gdir!r}")
    if not uexe or not os.path.isfile(uexe):
        raise FileNotFoundError(f"wt-unpack executable not found: {uexe!r}")

    if cache_path is None:
        cache_dir = os.path.join(env["work_dir"], "_cache")
        cache_path = os.path.join(cache_dir, "wt_unit_index_v2.json")

    fp = _cache_fingerprint(gdir)
    if not force and os.path.isfile(cache_path):
        try:
            cached = json.loads(Path(cache_path).read_text(encoding="utf-8"))
            if cached.get("schema_version") == 2 and cached.get("fingerprint") == fp:
                return cached
        except Exception:
            pass

    lang_csv = _run_wt_unpack_cat(uexe, os.path.join(gdir, "lang.vromfs.bin"), "lang/units.csv", timeout=60)
    if not lang_csv:
        raise RuntimeError("Failed to extract lang/units.csv via wt-unpack")

    char_blk = ""
    shop_blk = ""
    char_p = os.path.join(gdir, "char.vromfs.bin")
    if os.path.isfile(char_p):
        char_blk = _run_wt_unpack_cat(uexe, char_p, "config/unittags.blk", timeout=45) or ""
        shop_blk = _run_wt_unpack_cat(uexe, char_p, "config/shop.blk", timeout=30) or ""

    csv_units = _parse_units_csv(lang_csv)
    tag_units = _parse_unittags_blk(char_blk)
    shop_units = _parse_shop_blk(shop_blk)

    all_ids = sorted(set(csv_units.keys()) | set(tag_units.keys()))
    records = []
    for uid in all_ids:
        c = csv_units.get(uid, {})
        t = tag_units.get(uid, {})
        en_list = c.get("en", [])
        zh_list = c.get("zh", [])
        ru_list = c.get("ru", [])
        if not (en_list or zh_list or t):
            continue
        in_shop = uid in shop_units
        nation = shop_units.get(uid) or _infer_nation_from_id(uid) or t.get("nation", "")
        vtype = t.get("type") or "unknown"
        has_tags = bool(t)
        records.append({
            "id": uid,
            "type": vtype,
            "nation": nation,
            "in_shop": in_shop,
            "shop_en": c.get("shop_en") or (en_list[0] if en_list else uid),
            "shop_zh": c.get("shop_zh") or (zh_list[0] if zh_list else ""),
            "en": en_list[:6],
            "zh": zh_list[:6],
            "ru": ru_list[:3],
            "has_tags": has_tags,
        })

    payload = {
        "schema_version": 2,
        "game_dir": gdir,
        "fingerprint": fp,
        "count": len(records),
        "units": records,
    }
    try:
        os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
        Path(cache_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return payload


def find_units(query, index, vehicle_type=None, nation=None, limit=15):
    q_raw = str(query or "").strip()
    if q_raw.lower().endswith(".blk"):
        q_raw = q_raw[:-4]
    q_norm = _norm_key(q_raw)
    if not q_norm:
        return []
    tokens = [t for t in (_norm_key(p) for p in re.split(r"[\s/_,\-]+", q_raw)) if t]

    vtype_filter = (vehicle_type or "").strip().lower()
    nat_filter = (nation or "").strip().lower()
    nat_aliases = {"cn": "china", "us": "usa", "uk": "britain", "jp": "japan", "de": "germany", "germ": "germany", "ru": "ussr", "fr": "france", "it": "italy", "sw": "sweden", "il": "israel"}
    nat_filter = nat_aliases.get(nat_filter, nat_filter)

    scored = []
    for rec in index.get("units", []):
        if vtype_filter and rec.get("type") != vtype_filter:
            continue
        if nat_filter and rec.get("nation") != nat_filter:
            continue

        uid = rec["id"]
        uid_norm = _norm_key(uid)
        names = [uid, rec.get("shop_en", ""), rec.get("shop_zh", "")] + rec.get("en", []) + rec.get("zh", []) + rec.get("ru", [])

        best = 0
        if uid.lower() == q_raw.lower() or uid_norm == q_norm:
            best = 12000
        else:
            for nm in names:
                if not nm:
                    continue
                kn = _norm_key(nm)
                if not kn:
                    continue
                if kn == q_norm:
                    best = max(best, 10000)
                elif kn.startswith(q_norm):
                    best = max(best, 6000 - min(len(kn) - len(q_norm), 200))
                elif q_norm in kn:
                    best = max(best, 3500 - min(len(kn) - len(q_norm), 200))

            if best == 0 and len(tokens) > 1:
                joined = " ".join(_norm_key(nm) for nm in names if nm)
                if all(tok in joined for tok in tokens):
                    best = 2000 - min(len(uid_norm), 100)

        if best <= 0:
            continue

        # Prefer playable tech-tree units & exact primary shop name hits over variants/test stubs
        if _norm_key(rec.get("shop_en", "")) == q_norm or _norm_key(rec.get("shop_zh", "")) == q_norm:
            best += 450
            if _norm_key(rec.get("shop_en", "")) == q_norm:
                best += 150
        if rec.get("in_shop"):
            best += 600
        elif rec.get("has_tags"):
            best += 250
        if any(bad in uid.lower() for bad in ("_ai", "dummy_", "_football", "_race", "_event_", "_missile_test", "_tutorial", "_killstreak", "_demo")):
            best -= 1400

        scored.append((best, rec))

    scored.sort(key=lambda item: (-item[0], item[1]["id"]))
    out = []
    for sc, rec in scored[:limit]:
        entry = dict(rec)
        entry["score"] = sc
        out.append(entry)
    return out


def resolve_unit_details(unit_id, index=None, game_dir=None, wt_unpack_exe=None):
    """
    Resolve top-level DynModel name from aces.vromfs.bin, local UserSkins template/skins,
    and candidate .grp model pack locations for an exact unit_id.
    """
    env = wt_env.resolve_env(game_dir=game_dir, wt_unpack_exe=wt_unpack_exe)
    gdir = env["game_dir"]
    uexe = env["wt_unpack_exe"]
    userskins = env["userskins_dir"]

    rec = None
    if index:
        for u in index.get("units", []):
            if u["id"].lower() == unit_id.lower():
                rec = dict(u)
                break
    uid = rec["id"] if rec else unit_id
    vtype = (rec or {}).get("type", "unknown")

    # Lookup top-level model:t="..." in aces.vromfs.bin
    aces_p = os.path.join(gdir, "aces.vromfs.bin")
    model_name = None
    aces_blk_path = None
    if os.path.isfile(aces_p) and uexe and os.path.isfile(uexe):
        subdirs = list(_ACES_SUBDIRS.get(vtype, ())) + [d for d in _ALL_ACES_SUBDIRS if d not in _ACES_SUBDIRS.get(vtype, ())]
        variants = []
        for v in (uid, uid.replace("-", "_"), uid.replace("_", "-")):
            if v not in variants:
                variants.append(v)
        for sd in subdirs:
            for cand_id in variants:
                inner = f"{sd}/{cand_id}.blk"
                txt = _run_wt_unpack_cat(uexe, aces_p, inner, timeout=20)
                if not txt:
                    continue
                aces_blk_path = inner
                # Top-level unindented model:t="..."
                for line in txt.splitlines():
                    if line.startswith("model:t="):
                        m = re.match(r'^model:t="([^"]+)"', line)
                        if m:
                            model_name = m.group(1)
                            break
                if model_name:
                    break
            if model_name:
                break

    # Scan UserSkins for template_<uid> and any existing skins referencing <uid>.blk
    template_blk = ""
    local_blks = []
    if userskins and os.path.isdir(userskins):
        cand_tpl = os.path.join(userskins, f"template_{uid}", f"{uid}.blk")
        if os.path.isfile(cand_tpl):
            template_blk = cand_tpl
        target_blk_lower = f"{uid.lower()}.blk"
        for entry in sorted(os.listdir(userskins)):
            sub = os.path.join(userskins, entry)
            if not os.path.isdir(sub):
                continue
            for fn in os.listdir(sub):
                if fn.lower() == target_blk_lower:
                    full = os.path.join(sub, fn)
                    local_blks.append(full)
                    if not template_blk and entry.lower().startswith("template_"):
                        template_blk = full

    # Map vehicle type to wt-custom-skin pipeline mode ("ground" or "air")
    pipeline_type = "air" if vtype in ("air", "heli") else ("ground" if vtype == "ground" else vtype)

    return {
        "unit_id": uid,
        "blk_filename": f"{uid}.blk",
        "type": vtype,
        "pipeline_vehicle_type": pipeline_type,
        "nation": (rec or {}).get("nation", _infer_nation_from_id(uid)),
        "shop_en": (rec or {}).get("shop_en", uid),
        "shop_zh": (rec or {}).get("shop_zh", ""),
        "en_names": (rec or {}).get("en", []),
        "zh_names": (rec or {}).get("zh", []),
        "model_name": model_name,
        "aces_blk": aces_blk_path,
        "template_blk": template_blk,
        "local_skin_blks": local_blks,
    }


def _cli():
    ap = argparse.ArgumentParser(
        description="Search War Thunder vehicles by Chinese/English name or ID and resolve exact unit_id & DynModel."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("find", "resolve", "inspect"):
        sp = sub.add_parser(name)
        sp.add_argument("query", help="Chinese/English display name, partial ID, or exact unit_id")
        sp.add_argument("--type", dest="vehicle_type", choices=["ground", "air", "heli", "ship"], default=None)
        sp.add_argument("--nation", default=None)
        sp.add_argument("--limit", type=int, default=12)
        sp.add_argument("--game-dir", default=None)
        sp.add_argument("--wt-unpack-exe", default=None)
        sp.add_argument("--refresh-cache", action="store_true")
        sp.add_argument("--json", action="store_true")

    args = ap.parse_args()
    idx = build_or_load_index(
        game_dir=args.game_dir,
        wt_unpack_exe=args.wt_unpack_exe,
        force=args.refresh_cache,
    )

    if args.cmd == "find":
        hits = find_units(args.query, idx, vehicle_type=args.vehicle_type, nation=args.nation, limit=args.limit)
        if args.json:
            print(json.dumps({"query": args.query, "count": len(hits), "candidates": hits}, ensure_ascii=False, indent=2))
            return
        if not hits:
            print(f"No matching units for: {args.query}")
            raise SystemExit(1)
        print(f"Matches for '{args.query}' ({len(hits)} shown):")
        for h in hits:
            print(f"  {h['id']:32s} | {h['type']:6s} | {h['nation']:8s} | EN={h['shop_en']} | ZH={h['shop_zh']}")
        return

    if args.cmd == "inspect":
        detail = resolve_unit_details(args.query, index=idx, game_dir=args.game_dir, wt_unpack_exe=args.wt_unpack_exe)
        if args.json:
            print(json.dumps(detail, ensure_ascii=False, indent=2))
        else:
            for k, v in detail.items():
                print(f"  {k:22s}: {v}")
        return

    if args.cmd == "resolve":
        hits = find_units(args.query, idx, vehicle_type=args.vehicle_type, nation=args.nation, limit=5)
        if not hits:
            print(json.dumps({"ok": False, "query": args.query, "error": "NO_MATCH"}, ensure_ascii=False))
            raise SystemExit(1)
        best = hits[0]
        detail = resolve_unit_details(best["id"], index=idx, game_dir=args.game_dir, wt_unpack_exe=args.wt_unpack_exe)
        detail["match_score"] = best["score"]
        detail["other_candidates"] = [{"id": h["id"], "shop_en": h["shop_en"], "shop_zh": h["shop_zh"], "type": h["type"]} for h in hits[1:4]]
        if args.json:
            print(json.dumps(detail, ensure_ascii=False, indent=2))
        else:
            print(f"Resolved '{args.query}' -> {detail['unit_id']} ({detail['shop_en']} / {detail['shop_zh']})")
            print(f"  type={detail['type']} (pipeline={detail['pipeline_vehicle_type']}) | nation={detail['nation']} | model={detail['model_name']}")
            print(f"  template_blk={detail['template_blk'] or '(not generated in UserSkins yet)'}")
            if detail["other_candidates"]:
                alts = ", ".join(f"{c['id']}({c['shop_en']})" for c in detail["other_candidates"])
                print(f"  alternatives: {alts}")


if __name__ == "__main__":
    _cli()
