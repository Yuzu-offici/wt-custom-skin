# wt-custom-skin · War Thunder 3D Precision Custom Skin Plugin

An open-source [Antigravity](https://antigravity.google) plugin that turns War Thunder custom skin creation (`UserSkins`) into a reproducible, 3D-accurate GPU pipeline powered by `wt-unpack`, Blender 4.x Cycles, declarative multi-zone PBR `_n.dds` synthesis, and classic DX9 `A8R8G8B8` export.

支持战争雷霆**陆战载具（坦克 / IFV / 轮式战车）**与**空战载具（飞机 / 直升机）**。

> **使用形态说明**：本项目为 **AI Coding Agent 插件（Skill + Python/Blender 工具链）**，不是双击运行的独立 `.exe` 桌面软件。请将其安装至 Antigravity / Cursor / Claude Code / Cline / Roo Code 等支持本地命令行执行的 AI 客户端中，通过自然语言对话驱动全自动涂装制作（网页版聊天框无法直接执行本地命令）。

---

## 30 秒上手速查（直接发对话就能用）

1. **发图 + 说载具**：在 Antigravity 对话中发送 **1–6 张参考图**，说明目标载具名称（支持指定每张图贴哪里，例如车尾引擎盖、左右车体、机背主翼、垂尾；多图色调不同时可指定「用图 1 定整车底色」，系统会自动防色差紊乱）。
2. **先看 3D 六视角预览，随时指令改**：插件会先生成 **3D 六视角实机效果图**（不提前污染游戏目录）；你可以随时发指令改局部（放大立绘、换位置、补新图、调亮/换漆面）。
3. **满意再导出，游戏 `Alt + F9` 热刷新**：回复「确认部署」后，插件仅将纯净 DX9 `.dds` 与 `.blk` 写入 `UserSkins` 目录，车库按 **`Alt + F9`** 立即生效。

### 3 句万能对话模板（直接复制）
- **单图省心版**：`用这张图给【载具名】做自定义涂装，先给我出配色方案和 3D 六视角预览。`
- **多图指定部位版**：`用这 3 张图给【载具名】做涂装：按图 1 定整车配色，图 1 贴车体左侧，图 2 贴车尾引擎盖（局内常看），图 3 贴车体右侧，先出预览图。`
- **预览后局部微调版**：`车尾的立绘再放大一点，整车漆面换成高光冰瓷清漆，改完再给我看一次预览；没问题就部署进游戏。`

---

## Key Features

- **Zero-Hardcode Environment Discovery (`wt_env.py`) & Bilingual Vehicle Unit Resolver (`wt_unit_lookup.py`)**: Automatically locates Steam `libraryfolders.vdf` / War Thunder, Blender 4.x (+ bundled Python), and `wt-unpack`, with a built-in `--doctor` diagnostic command. `wt_unit_lookup.py` reads `lang.vromfs.bin`, `char.vromfs.bin`, and `aces.vromfs.bin` via `wt-unpack` (with local mtime-fingerprinted index caching) to resolve Chinese/English display names (`苏-39`, `96B`, `T-80UD`, `M1A1 HC`, `大和`, etc.) into exact internal `unit_id`, tech-tree nation, vehicle type, top-level DynModel name, and existing `UserSkins` templates.
- **4-View Pixel↔UV/3D Lookup Cache & Sub-Second RGB Proof (`wt_uv_lookup.py`)**: One-time 1-sample Blender AOV pass (`build` or `prep_wt_vehicle.py --build-lookup-cache`) bakes a compact `lookup_cache.npz` (`clay_4view.png` + `slots_4view.png`) storing per-pixel material slot, top-left UV, metric 3D world position, and surface normal. Enables sub-50ms `pick X,Y` reverse lookup directly to `skin_spec.json` `center`/`proj_dir` hints and ~0.35s pure-NumPy `proof --auto-dir` texture registration checks on 4K PNG/TGA/DX9 DDS without launching Blender.
- **Single-Command 3D Preprocessing, Safe-Zone Solver & UV-Conflict Detection (`prep_wt_vehicle.py`)**: Unpacks LOD 0 glTF + raw textures (with `--grp` and nation-prefix fallback), auto-parses official `template_<unit>/<unit>.blk` (`replace_tex` + `set_tex`), maps all cross-slot textures (including modern MBT multi-addon armor `*_add`/`*_trophy`/`*_sep*`/`*_blade`, accessories, `net_*`/`optic_glass*`), computes **exact multi-part UV conflict masks** (`body_uv_conflict.png` / `turret_uv_conflict.png` isolating both mirrored AND same-side shared/repeated UV islands), runs **BVHTree raycast `safe_zones` solving** to compute exact unoccluded flat `safe_rect` & maximum inscribed `safe_circle` for every ground & air zone, auto-clusters ground wheel axles, pre-bakes native-aspect 4K/2K Cycles 3D AO & edge bevels, and outputs `vehicle_profile.json`.
- **Declarative 3D Baking, Native Vector Text/Marks, Symmetric Mirror Pairing, SHA-256 Incremental Cache, `--brief` Receipts & 3-Tier Surface Auto-QC (`bake_wt_skin.py` + `compose_wt_skin.py` + `qc_wt_skin.py`)**: Drives all 3D projection baking (including `digital_pixel_camo`, `organic_camo`, `mecha_hex_livery`, `bare_metal_paneled`, `baroque_silver_livery`, `ceremonial_livery`, `obsidian_ceremonial`, `dual_lr_split`, plus optional `hazard_stripes`, `custom_frame`, `allow_lr_mirror`, **native zero-PNG declarative `shape: "text"` callsigns & 9 procedural tactical `shape: "mark"` vectors**, and **`"mirror_pair": true`** automatic L/R independent symmetric pairing keeping text forward-readable) with **SHA-256 per-part & per-decal incremental caching** (unchanged layers skip re-baking, slashing single-decal/callsign iteration time up to 8.4× and zero-change skips up to 76×) and **`--brief` compact JSON receipts** (auto-redirecting verbose Blender logs to `_logs/`, cutting LLM/DeepSeek log noise by ~96%), coupled historical weathering, theme-matched 4-frame aircraft afterburner `jet_flame_diamonds.dds`, declarative **`preserve_native_regions`** (restoring native `_c`/Alpha/`_n` strictly before mipmap generation) + **orange UV-conflict diagnostic maps**, **revision snapshot stack** (`revisions/rev_NNN/`, `--list-revisions`, `--rollback`, `--compare` side-by-side A/B contact sheets), **UV-compatibility-checked multi-variant family `.blk` generation + gap-slot auto-fill (`--family-blks`, `--check-family`)**, **static pre-deploy verifier (`verify_skin_delivery` supporting directories, single `.blk`, and zero-extract `.zip` packages, symlink/traversal guards, `.blk` comment stripping, DX9 DDS + TGA headers, Alpha-capability checks, `--unit` & `--profile` wildcard/aspect-ratio audits) + SHA-256 `delivery_receipt.json` + one-click WT Live release ZIP packager (`--pack-wtlive`)**, **automatic 3D `BVHTree` graphic-integrity + 3-tier Surface Checks (UV seam $\Delta E$, Mip-3 readability, mirrored-text risk)**, and **`--fast-preview`** rapid draft 6-view + full Cycles 6-view & orthographic `--closeup --ruler` preview rendering from a single `skin_spec.json`.
- **Offline Single-File 3D/2D Interactive Studio Workbench (`export_studio_preview.py`)**: Extracts a lightweight aligned 3D mesh from the vehicle's glTF in ~0.4s and exports a zero-CDN, 100% offline `studio_preview.html` combining a live orbiting 3D viewport with an interactive 2D metric tangent-plane decal drag/scale/rotate editor (`safe_rect`/`safe_circle` snapping + one-click `skin_spec.json` export).
- **Declarative Multi-Style & PBR Engine (`wt_skin_toolkit.py`)**:
  - **8 Livery Composition Styles × 12 PBR Surface Presets (96 free combinations)**, empirically calibrated against 20 top-downloaded War Thunder Live skins (pure dielectric `B=0` anime/painted airframes, brushed satin `R=82/B=204` bare aluminum, high-contrast mecha PBR, and weathered matte ground steel);
  - **Modern MBT Ground Enhancements**: multi-addon armor & native-aspect baking, coordinated accessories (`generate_ground_accessory_textures()` for canvas bags, ammo boxes, jerrycans, MGs, tracks) + national camo-tile fallback (`us_camo_olive*` etc.), `alpha_mask` cutout preservation for `net_*` / `optic_glass*`, and `set_tex` + `replace_tex` + `camo_skin_tex` dual-block BLK writer;
  - **Dedicated Aircraft Enhancements**: auto `_c*` vs `_a*` suffix detection (`parse_template_blk`), aviation panel-line & rivet preservation (`extract_aircraft_panel_lines`), 6-zone aircraft UV isolation (`isolate_aircraft_projection_masks`), global scratch removal (`write_clean_aircraft_detail_overrides`), coordinated pylon/drop-tank/pod textures (`generate_aircraft_store_textures`), and multi-variant `.blk` + `camo_skin_tex` support;
  - Query all styles anytime with `python ./skills/wt-custom-skin/scripts/wt_skin_toolkit.py --list-styles`;
  - Ground (`Alpha=0` + optional cutout `alpha_mask`) & Air (`Alpha=255`, optional `_dmg` slots) 128-byte classic DX9 `A8R8G8B8` DDS writer.
- **Declarative 3D Air Ordnance Engine (`paint_wt_ordnance.py`)**: Automatically discovers every missile, drop tank, targeting pod & guided bomb carried by any aircraft from `aces.vromfs.bin`, unpacks LOD 0 glTF + native textures from `aces.grp`, resolves true independent `_c`/`_n` prefixes, bakes pixel-exact 3D cylindrical `(t, θ)` color rings, dual-sided non-mirrored stencil text, wrap emblems, radial cruciform fins & IR seeker glass protection while preserving native rivet normals, renders a multi-ordnance showcase board, and incrementally merges DX9 `.dds` entries into existing aircraft `.blk` files.
- **BBox-Adaptive 6-View QA Renderer & Ortho Ruler Closeups (`render_wt_6view.py`)**: Auto-computes 6 camera angles and studio lighting from `vehicle_profile.json`, links physical clearcoat vs. matte rubber masks, supports `--closeup <zones> --ruler` metric coordinate overlays, and outputs a `3×2` verification sheet + inspectable `.blend`.
- **Image-Driven Style & Multi-Image Palette Anchoring (`analyze_ref_style.py` + `make_concept_board.py`)**:
  - Accepts **1–6 player-provided reference images** with optional `--palette-anchor` / `--decal-only` / `--ref-labels`; automatically detects multi-image color divergence in CIELAB and locks Image 1 as the palette anchor to prevent muddy palettes while blending extra decals cleanly into their assigned zones;
  - Outputs both a `1920×1080` visual concept board (with per-image placement badges) and a machine-readable `*_blueprint.json` directly consumable by Blender 3D baking scripts (`wt_skin_toolkit.load_design_blueprint()`).
- **Preview-Before-Deploy Guided UX**: Generates 3D 6-view preview renders in the workspace first for iterative natural-language refinement, and writes ONLY clean `.dds` + `.blk` files into `UserSkins` once the player confirms.
- **Optional Advanced Visual Handbook (`skills/wt-custom-skin/resources/handbook.html`)**: Available for users who want an interactive 8×12 style mixer, live PBR shader preview, or an optional multi-image zone slot planner (not required for standard chat usage).
- **Chinese User Guide**: [docs/USER_GUIDE.md](./docs/USER_GUIDE.md)

---

## Prerequisites

Third-party binaries are **not** bundled in this repository. Please install them separately:

1. **War Thunder** (Steam or standalone client)
2. **Blender 4.2 LTS+** — [blender.org/download/lts/4-2](https://www.blender.org/download/lts/4-2/)
3. **`wt-unpack`** — exports `.grp` / `.dxp.bin` directly to glTF 2.0 + clean PNG textures
4. **Python packages** (install into Blender's bundled Python if system Python is read-only): `Pillow`, `numpy`, `opencv-python`
5. *(Optional)* **`dsh-blender` MCP plugin** — enables managed GPU background jobs (`blender_run`) and live GUI viewport attachment.

---

## Installation (Antigravity Plugin)

### Windows (PowerShell)
```powershell
git clone https://github.com/Yuzu-offici/wt-custom-skin.git
cd wt-custom-skin
.\install.ps1
```

### Manual (macOS / Linux / Windows)
Copy the repository folder to:
- Windows: `%USERPROFILE%\.gemini\config\plugins\wt-custom-skin\`
- macOS / Linux: `~/.gemini/config/plugins/wt-custom-skin/`

### Optional Local Configuration
If auto-discovery does not find your custom install path, copy `config.example.json` to `config.json` (or `~/.gemini/config/wt-custom-skin.json`) or set environment variables:
- `WT_GAME_DIR`
- `WT_WORK_DIR`
- `WT_BLENDER_EXE`
- `WT_UNPACK_EXE`

Run the health check:
```powershell
python .\skills\wt-custom-skin\scripts\wt_env.py --doctor
```

---

## Quick Start

```powershell
# 1. Environment check
python .\skills\wt-custom-skin\scripts\wt_env.py --doctor

# 2. Unpack & 3D diagnose any ground/air vehicle (generates vehicle_profile.json + 4K AO)
python .\skills\wt-custom-skin\scripts\prep_wt_vehicle.py --unit it_freccia --model freccia --vehicle-type ground

# 3. Analyze player reference image(s) -> auto-derive style, engineering palette & concept board
python .\skills\wt-custom-skin\scripts\analyze_ref_style.py --ref reference.jpg --out-json design_blueprint.json
python .\skills\wt-custom-skin\scripts\make_concept_board.py --ref reference.jpg --style auto --pbr-preset auto --out concept_board.png

# (Optional) Or inspect all 8x12 built-in presets and override manually
python .\skills\wt-custom-skin\scripts\wt_skin_toolkit.py --list-styles
python .\skills\wt-custom-skin\scripts\make_concept_board.py --ref reference.jpg --style racing_livery --pbr-preset candy_clearcoat --out concept_board.png

# 4. Initialize declarative skin_spec.json (auto-filled with safe_zones), bake, run Auto-QC & render 6-view + ruler closeups
python .\skills\wt-custom-skin\scripts\bake_wt_skin.py --init-spec --profile vehicle_profile.json --blueprint design_blueprint.json --out skin_spec.json
python .\skills\wt-custom-skin\scripts\bake_wt_skin.py --spec skin_spec.json
python .\skills\wt-custom-skin\scripts\compose_wt_skin.py --spec skin_spec.json --render-preview --closeup auto --ruler

# 5. After confirming the 6-view preview, deploy clean DX9 .dds & .blk into UserSkins
python .\skills\wt-custom-skin\scripts\compose_wt_skin.py --spec skin_spec.json --deploy
```

In War Thunder's hangar, select your generated folder under **UserSkins** and press **`Alt + F9`** to hot-reload.

---

## Repository Structure

```text
wt-custom-skin/
├── plugin.json
├── README.md
├── LICENSE
├── NOTICE
├── .gitignore
├── config.example.json
├── install.ps1
├── assets/
│   └── logo.svg
├── rules/
│   └── AGENTS.md
└── skills/
    └── wt-custom-skin/
        ├── SKILL.md
        ├── references/
        │   ├── wt_dds_pbr_spec.md
        │   ├── aircraft_dds_spec.md
        │   └── blender_3d_pitfalls.md
        ├── resources/
        │   └── handbook.html
        └── scripts/
            ├── wt_env.py
            ├── analyze_ref_style.py
            ├── prep_wt_vehicle.py
            ├── bake_wt_skin.py
            ├── compose_wt_skin.py
            ├── qc_wt_skin.py
            ├── paint_wt_ordnance.py
            ├── wt_skin_toolkit.py
            ├── render_wt_6view.py
            └── make_concept_board.py
```

---

## License & Legal Notice

- Plugin source code and documentation are released under the **Apache License 2.0** ([LICENSE](./LICENSE) / [NOTICE](./NOTICE)). *(Historical releases up to `v1.7.2` remain available under their original MIT License.)*
- This repository contains **no** copyrighted game assets, unpacked models, textures, or third-party character artwork. War Thunder is a trademark of Gaijin Entertainment.
