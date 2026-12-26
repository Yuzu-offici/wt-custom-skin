---
name: wt-custom-skin
description: >-
  End-to-end 3D precision pipeline for creating War Thunder ground and air vehicle custom skins (UserSkins) using image-driven style & palette derivation, wt-unpack, Blender Cycles GPU 3D projection/AO baking, 8 livery styles x 12 declarative multi-zone PBR _n.dds presets (including aircraft-calibrated presets, panel lines, pylon/drop-tank matching & global scratch removal), and classic DX9 A8R8G8B8 export.
  Use whenever the user provides reference artwork or asks to design, unpack, paint, polish, refine wheels/tires, pick a livery/PBR style, generate a concept board, or build a War Thunder custom skin / itasha / camouflage for any tank, IFV, wheeled vehicle, aircraft, or helicopter.
---

# War Thunder 3D Precision Custom Skin Pipeline (`wt-custom-skin`)

End-to-end workflow for building high-precision War Thunder `UserSkins` from native LOD 0 3D models via **Image-Driven Style & Multi-Image Palette Anchoring (`analyze_ref_style.py`)** + `wt-unpack` + Blender 4.x Cycles GPU + **8 Livery Styles × 12 Declarative PBR Presets** + classic DX9 `A8R8G8B8` DDS export.

## Mandatory 3-Stage Player Guidance Protocol (UX First)

Keep technical jargon out of player-facing prompts and guide the user cleanly through 3 checkpoints:

### Stage A — Onboarding & Multi-Image Capabilities (First Turn / Incomplete Brief)
Whenever a user starts a new skin request without specifying full placement details, give a brief 3-point capability reminder in plain language:
1. **支持多图指定部位**：可以一次发送 1–6 张图片并直接说明贴哪里（实战视角提示：陆战第三人称最常看到 **车尾引擎盖与炮塔后部**，空战最常看到 **机背主翼与垂尾**）。
2. **多图异色不紊乱**：如果几张参考图色调差距大，可以指定「用图 1 定整车底色」，其余图仅作局部贴图并自动做边缘融色（系统也会通过 CIELAB 色差自动检测并默认锚定图 1）。
3. **先看 3D 六视角预览，满意再部署**：效果图只保存在预览区，不提前写入游戏 `UserSkins` 目录；看到六视角渲染图后可以随时用指令局部微调，确认满意后再导出到游戏目录。

### Stage B — Plain-Language Design Confirmation Card (Before Baking)
Before running heavy 4K GPU baking (unless the user asked to build directly), present a concise table showing:
- **目标载具**与**视角类型**（陆战 / 空战）
- **图片 ↔ 部位映射表**（标明哪张图定整车底色、每张图贴在哪个部位；若检测到多图色差则明确告知已启用主色调锚定防紊乱）
- **推荐风格与漆面组合（A / B / C）**及 5 色简明说明

### Stage C — 6-View Preview Explanation + Refinement Menu (Before Deploying to `UserSkins`)
After rendering `render_wt_6view.py`:
- **不要将效果图或未确认的草稿写入游戏 `UserSkins` 目录**（除非用户在开工指令中明确要求直接部署；且正式部署时 `UserSkins/<skin>/` 内**严禁**混入任何预览 `.png`）。
- 明确告诉用户：**「这是 3D 实机六视角效果预览图（尚未写入游戏目录），用于核查各面贴图、比例与配色是否符合预期」**。
- 固定附带一段简明 **「下一步可选操作（直接发指令即可）」**：
  - **确认导出**：回复「确认部署」→ 立即导出 4K DX9 `.dds` 与 `.blk` 到游戏 `UserSkins` 目录（游戏内按 `Alt + F9` 热重载）。
  - **局部微调示例**：
    - 调整部位/补图：如「把图 2 放到车尾引擎盖，让我局内随时看到」「左翼立绘再放大 20%」
    - 调整色温/明暗：如「整车底色提亮一点」「把车尾色调改暖」
    - 切换漆面质感：如「换成高光冰瓷清漆 / 换成写实哑光 / 换成糖果清漆」

*(Note: `resources/handbook.html` contains an optional advanced visual slot mapper & PBR simulator; only mention it lightly when a user asks for visual controls, never force it into the normal chat flow.)*

---

## Step 0: Environment Preflight (Zero Hardcoded Paths)

Run the environment doctor first whenever starting on a new machine or workspace:
```powershell
python ./scripts/wt_env.py --doctor
```
- `wt_env.py` automatically checks CLI flags → env vars (`WT_GAME_DIR`, `WT_WORK_DIR`, `WT_BLENDER_EXE`, `WT_UNPACK_EXE`) → `config.json` → Steam `libraryfolders.vdf` & OS Blender paths.
- On Windows, prefer running Pillow/NumPy/OpenCV helper scripts with `blender_python` reported by `wt_env.py` if the system Python is read-only.

## Step 1: Confirm Target Vehicle & Design Style/Palette (Image-Driven or Menu Pick)

1. Identify the **exact War Thunder unit ID** & top-level DynModel name directly from the local client's `lang.vromfs.bin` + `char.vromfs.bin` + `aces.vromfs.bin` via [wt_unit_lookup.py](./scripts/wt_unit_lookup.py) (resolves Chinese/English display names across ground, air, heli, and naval units with cached sub-50ms lookups, eliminating variant guesswork like `"苏-39"` -> `su_25tm`):
   ```powershell
   python ./scripts/wt_unit_lookup.py resolve "苏-39"
   python ./scripts/wt_unit_lookup.py find "T-80UD" --type ground
   ```
2. **Mode A — Player Provides 1–6 Reference Images (Image-Driven Auto Design + Palette Anchoring)**:
   - Run [analyze_ref_style.py](./scripts/analyze_ref_style.py) or [make_concept_board.py](./scripts/make_concept_board.py) with `--style auto --pbr-preset auto` (pass `--palette-anchor 1` / `--decal-only img2.jpg` / `--ref-labels "车体左面" "车尾引擎盖"` when multiple images or zone assignments are given):
     ```powershell
     python ./scripts/make_concept_board.py --ref img1.jpg img2.jpg --palette-anchor auto --ref-labels "主色调+车体左面" "车尾引擎盖" --style auto --pbr-preset auto --out concept_board.png
     ```
   - Automatically detects multi-image color divergence (`multi_image_analysis.has_conflict` in CIELAB $\Delta E$ / brightness / warm-cool clash): if conflicting palettes are detected and no explicit anchor was set, it **automatically locks Image 1 as the palette anchor** and keeps extra images decal-only so the vehicle base paint never turns muddy.
   - Assigns **5 vehicle-ready engineering color roles** + **4-layer wheel/tire colors**, recommends **Top-3 (Style × PBR) proposals (A/B/C)**, renders the `1920×1080` concept board (with per-image placement badges), and saves `*_blueprint.json`.
   - Present the Stage B Confirmation Card so the user can accept Plan A, switch to B/C, change the palette anchor, or adjust zone placements.
   - If dense watermarks are present in a reference image, state this objectively and offer 3 options (use image palette for original styled livery / swap with clean artwork / proceed with original image).
3. **Mode B — Menu Pick (When no image is provided or user wants a specific genre)**:
   - Query `python ./scripts/wt_skin_toolkit.py --list-styles` and offer the **8 Livery Styles × 12 PBR Surface Finishes** (96 free combinations):
     - **8 Livery Styles**: `itasha_clean`, `astral_elegance`, `cyber_mecha`, `racing_livery`, `splinter_camo`, `historical_realistic`, `stealth_blackgold`, `bare_metal_ace`.
     - **12 PBR Surface Finishes**: `gloss_porcelain`, `gloss_metallic`, `candy_clearcoat`, `ceramic_pastel`, `air_itasha_silk` (空战丝缎痛机), `air_stealth_ram` (五代机吸波隐身), `anodized_titanium`, `bare_aluminum`, `tactical_satin`, `carbon_stealth`, `weathered_matte`, `desert_dusty`.

## Step 2: Single-Command Unpack, 3D Safe-Zone & UV-Conflict Pre-Bake

Run [prep_wt_vehicle.py](./scripts/prep_wt_vehicle.py) to unpack LOD 0 glTF + raw textures (supports `--grp` and nation-prefix fallback), auto-parse `UserSkins/template_<unit>/<unit>.blk` if present, group **all** material slots, render a vehicle-type-specific 4-view reference sheet, compute **exact multi-part UV conflict masks** (`body_uv_conflict.png` / `turret_uv_conflict.png` catching mirrored AND same-side shared/repeated UV islands), run **BVHTree raycast geometry solving (`safe_zones`)** to calculate exact unoccluded flat `safe_rect` and maximum inscribed `safe_circle` (`center_u, center_v, max_radius`) for every ground & air zone (`engine_deck`, `turret_top`, `ufp`, `left_side`, `right_side`, `rear_hull`, `turret_left/right/rear`, `top_planform`, `top_wing_left/right`, `bottom_belly`, `tail_left/right`, `fuselage_left/right`), auto-cluster wheel axles, pre-bake 4K/2K Cycles GPU 3D AO & edge bevels, and emit `vehicle_profile.json`:
```powershell
python ./scripts/prep_wt_vehicle.py --unit <unit_id> --model <model_name> --vehicle-type ground
python ./scripts/prep_wt_vehicle.py --unit <unit_id> --model <model_name> --vehicle-type air [--template-dir <UserSkins/template_unit>] [--grp <path_to_grp>] [--build-lookup-cache]
```
*(Add `--skip-unpack` or `--skip-ao` for fast re-runs. Add `--build-lookup-cache` — or run [wt_uv_lookup.py](./scripts/wt_uv_lookup.py) directly on any unpacked `.gltf` — to bake a 4-view pixel↔UV/3D lookup cache for instant reverse picking of 3D `center`/`proj_dir` coords via `pick` and sub-second pure-NumPy RGB texture proofing via `proof --auto-dir` without launching Blender.)*

## Step 3 & Step 4: Declarative `skin_spec.json` + Unified Cycles GPU 3D Baker (DO NOT Hand-Code Blender Shaders)

**CRITICAL (Especially for DeepSeek & Multi-Turn Refinements)**: Do NOT write ad-hoc 300-line Blender ShaderNode or OpenCV compositing scripts from scratch for standard vehicles. Always use the deterministic declarative engine ([bake_wt_skin.py](./scripts/bake_wt_skin.py) + [compose_wt_skin.py](./scripts/compose_wt_skin.py)) driven by a persistent `skin_spec.json`:

1. Initialize a starter `skin_spec.json` pre-populated with all detected `safe_zones` (`safe_rect` and `safe_circle` metrics):
   ```powershell
   python ./scripts/bake_wt_skin.py --init-spec --profile <vehicle_profile.json> --blueprint <design_blueprint.json> --skin-name <skin_name> --out skin_spec.json
   ```
2. Edit ONLY the `"decals"` array (and optional `"palette_override"` / `"pbr_override"` / `"base_coat"` / `"weathering"` / `"afterburner"` / `"preserve_native_regions"` / `"extra_units"`) in `skin_spec.json`:
   - Supported `base_coat.pattern` presets include `auto`, `clean_split`, `geometric_split`, `racing_stripe`, `splinter_camo`, `digital_pixel_camo` (3D multi-scale pixel camo), `organic_camo` (3D soft-edge historical military camo), `mecha_hex_livery` (matte armor + metallic hexagonal honeycomb clusters), `bare_metal_paneled` (per-panel aluminum tonal modulation + matte anti-glare tulip), `solid_tactical`, `dual_lr_split`, `ceremonial_livery`, `obsidian_ceremonial`, and `baroque_silver_livery`. Also supports `base_coat.hazard_stripes: true` (ground skirt diagonal caution stripes) and `base_coat.use_radial_wheels: false` (for skirted tracked MBTs).
   - Optional `"preserve_native_regions"` list (`mode: "uv_box" | "mask_file" | "alpha_cutout" | "source"` with `restore_c`, `restore_alpha`, `restore_n`) restores native unpacked Albedo (incl. cutout Alpha) and native `_n` (smoothness, metalness, raw un-smoothed normals) strictly **before** DX9 mipmap generation.
   - Optional `"weathering"` block (`enabled`, `panel_variation`, `chipping_strength`, `dirt_strength`, `grime_strength`) couples Albedo weathering physically with `_n.dds` roughness/metalness (bare-steel chips `B=204`, matte dust/grime `R` drop, per-panel roughness modulation).
   - Optional `"afterburner"` (`auto` | `theme` | `none` | `off`) generates theme-matched 4-frame `jet_flame_diamonds.dds` or transparent `no_jet_flame.dds` for early non-afterburning jets.
   - Optional `pbr_override` supports `edge_strength`, `ao_base`, `ao_art`, `gamma`, and `normal_strength` (edge-preserving bilateral smoothing of raw cast/mud micro-noise under gloss clearcoats).
   - Each decal specifies: `"id"`, `"zone"` (e.g. `engine_deck`, `turret_top`, `ufp`, `left_side`, `right_side`, `rear_hull`, `top_planform`, `tail_left`), `"image"` (optional when using built-in vector shapes), `"shape"` (`soft_rect` | `portrait` | `full_rect` | `circle` | `ring` | **`text`** | **`mark`**), `"placement"` (`safe_rect` | `safe_circle` | `valid_bbox` | `manual`), `"scale"`, `"offset": [du, dv]`, `"rotation_deg"`, `"feather"`, `"z_order"`, plus optional `"custom_frame"` (for arbitrary sloped cheeks/panels), `"allow_lr_mirror"` (for mirror-safe symmetric side-skirt ornaments), and **`"mirror_pair": true`** (auto-expands a single left/right decal into two independent opposite-side decals using exact right-handed tangent symmetry `u -> -u`, keeping text forward-readable while mirroring directional icons/artwork symmetrically; override via `"mirror_flip_x": true|false`).
   - **Native Declarative Vector Text & Tactical Marks (Zero External PNGs)**: Set `shape: "text"` (`text`, `text_color`, `font`: `bold|mono|stencil|sans|serif|zh`, `tracking`, `stroke_width`, `bg_color`, `border_color`, `bg_cut`) to render crisp multi-line/CJK callsigns directly from `skin_spec.json` (editing a vehicle number re-bakes ONLY that layer via SHA-256 cache in ~3–4s). Set `shape: "mark"` (`mark: {"kind": "plate"|"frame"|"chevron"|"arrow"|"hazard_band"|"bands"|"star"|"stencil_box"|"ticks", ...}`) for 2× supersampled procedural military markings without writing helper Pillow scripts.
   - **Circular emblems / rings (`shape: "circle"` or `"ring"`, `placement: "safe_circle"`)**: Automatically placed at the exact unoccluded `safe_circle.center` inside `safe_circle.max_radius * scale` with 1:1 aspect ratio, 6% guard padding, and depth-slab gating — mathematically guaranteed **zero hatch/projection notches**!
   - **Multi-turn user refinements**: Modify ONLY the specific JSON fields in `skin_spec.json` (e.g. adjust `scale`, `offset`, `zone`, `pbr_preset`, `palette_override`) and re-run `bake_wt_skin.py` + `compose_wt_skin.py` — never rewrite custom scripts from scratch.
3. Run the unified Cycles GPU 3D baker (enforces `extension='CLIP'`, strict normal + 3D depth-slab gating, exact right-handed tangent frames `T_u × T_v = N_proj`, native aspect-ratio preservation, automatic 3D radial cylindrical wheel/hub baking, and **SHA-256 per-part & per-decal incremental caching** — unchanged base coats & decals skip re-baking automatically, cutting single-decal refinement time from ~140s to ~12s; pass `--force` to ignore cache, and pass `--brief` to suppress verbose Blender logs into `_logs/` and print a compact JSON receipt to save LLM tokens):
   ```powershell
   python ./scripts/bake_wt_skin.py --spec skin_spec.json --brief
   ```
- See [blender_3d_pitfalls.md](./references/blender_3d_pitfalls.md) for custom/advanced Blender GPU details.

## Step 5: Deterministic Multi-Zone UV-Isolated Composite, Auto-QC & 6-View Preview (Before Game Deployment)

Run [compose_wt_skin.py](./scripts/compose_wt_skin.py) **without `--deploy`** first (pass `--brief` to keep LLM context ultra-compact with JSON receipts; use `--fast-preview` during rapid multi-turn layout tweaks for 6-sample 640×360 draft 6-view renders without writing `.blend`, then switch to full `--render-preview` for final Stage C review; add `--closeup auto --ruler` whenever inspecting fine details like turret emblems or engine decks):
```powershell
python ./scripts/compose_wt_skin.py --spec skin_spec.json --render-preview --brief [--fast-preview] [--closeup auto --ruler]
```
What this enforces automatically:
1. Isolates every decal layer via `wt_skin_toolkit.isolate_decal_layers()` — automatically masking out `body_uv_conflict.png` / `turret_uv_conflict.png` (eliminates radiator grille / mudguard / shared-UV tearing), left/right mirrors, ground wheels/hubs, aircraft mechanical bays/nozzles, and enforcing `z_order` priority.
2. Composites 3D Cycles AO + micro-rivets (ground) or pure normal-map aviation seams (`pure_normal=True`, zero stock decal ghosting on aircraft) + edge bevel highlights via `apply_3d_ao_and_edge(..., preset=bp["pbr_calibrated"])`.
3. **Runs Automatic 3D Quantitative Integrity & 3-Tier Surface QC ([qc_wt_skin.py](./scripts/qc_wt_skin.py)) -> `qc_report.json`**:
   - Raycasts every decal against the full 3D mesh (`BVHTree`) AND final isolated UV masks to measure true 3D `visible_completeness_pct`, 36-sector `circle_roundness_pct`, exact `occluders` (turret/hatch/`net_*`/`mg_*`), directional `notch_direction`, fragmentation, and generates exact numeric `suggested_spec_patch` (`offset`, `scale`) for `skin_spec.json`.
   - **3-Tier Surface Checks (`surface_checks`)**: (a) true 3D **UV seam CIELAB $\Delta E$ color-mismatch audit** (`uv_seam_audit`), (b) **Mip-3 far-distance readability & contrast retention audit** (`mipmap_readability`, flags `LOW_MIP_CONTRAST_LOSS`), and (c) **mirrored-text risk detection** (`mirrored_text_risks`, flags `MIRRORED_TEXT_RISK` when an `allow_lr_mirror: true` decal contains asymmetric text-like stroke bands).
   - **Mandatory Self-Repair Loop (Critical for DeepSeek / text-only models)**: If `qc_report.json` reports `status="fail"` (e.g., `CIRCLE_NOTCH_DETECTED`, `OCCLUDED_BY_OTHER_PART`, `CLIPPED_OFF_ARMOR_EDGE`), apply `suggested_spec_patch` in `skin_spec.json` and re-run `bake_wt_skin.py` + `compose_wt_skin.py` before presenting the preview!
4. Writes final preview PNGs ONLY to workspace `final_png/`, automatically emits **orange UV-conflict & native-preserve diagnostic maps** (`final_png/_diagnostics/*_conflict_diag.png`), auto-archives a **revision snapshot** (`revisions/rev_NNN/` storing `skin_spec.json`, `qc_report.json`, and 6-view preview — supporting `--list-revisions`, `--rollback <N>`, and `--compare <A>,<B>` side-by-side A/B contact sheets), and renders the `3×2` 6-view preview (plus optional orthographic `closeup_<zone>_ruler.png` metric grid views) via [render_wt_6view.py](./scripts/render_wt_6view.py) — **without touching `UserSkins`**. Pass `--export-studio` (or run [export_studio_preview.py](./scripts/export_studio_preview.py)) to generate a zero-CDN offline **3D/2D interactive decal positioning workbench** (`studio_preview.html`) that exports updated `skin_spec.json`.
5. Inspect the 6-view contact sheet (and closeups if rendered) + `qc_report.json`, then present the Stage C **6-View Preview + Refinement Menu** to the user.

## Step 6: Confirmed DX9 Deployment to `UserSkins`, Static Verification & WT Live Packaging

Once the user confirms satisfaction with the 6-view preview (or requests immediate export), run the exact same command with `--deploy` (add `--family-blks` for UV-compatibility-checked multi-variant `.blk` + gap-slot auto-fill, `--pack-wtlive` to build a clean 2-layer WT Live release `.zip`, or `--no-mipmaps` to opt out of DX9 full mipmaps):
```powershell
python ./scripts/compose_wt_skin.py --spec skin_spec.json --deploy [--family-blks] [--pack-wtlive] [--brief]
```
This automatically:
1. Reconstructs multi-zone `_n.dds` from unpacked `*_n_normal.png` via `build_normal_dds_from_preset()` (with physical weathering/panel-variation roughness coupling and pre-mipmap `preserve_native_regions` restoration).
2. Coordinates ground accessories + national camo-tile fallback (while skipping `net_*` / `optic_glass*` cutouts) OR aircraft pylons/drop-tanks + `clean_air_detail=True` + optional theme `jet_flame_diamonds.dds`.
3. With `--family-blks`, classifies sibling family variants via `classify_family_variant_compatibility()` into `direct_compatible`, `addon_slot_gap` (auto-generating matching theme textures for variant-only slots such as `t_80ud_478be_c*` or `m1a2_sep_c*`), and `uv_incompatible` (safely skipped to prevent cross-topology UV smearing).
4. Exports ONLY clean 128-byte classic DX9 `A8R8G8B8` mipmapped `.dds` and `.blk` files into `UserSkins/<skin_name>/` (with automatic stray-PNG guard), runs **static pre-deploy verification (`verify_skin_delivery()`, also supporting single `.blk` and zero-extract `.zip` inspection with `--unit` & `--profile`)** checking symlink/path-traversal hygiene, `.blk` comment stripping & syntax, exact filename case, 128B DX9 DDS / TGA headers (rejecting `DX10`), Alpha capability on `set_tex`/`_n`, wildcard & aspect-ratio hints, and mipmap byte completeness, and writes a SHA-256 `delivery_receipt.json` to workspace `final_dir` (never polluting `UserSkins`).
5. When `--pack-wtlive` is passed, packages the verified skin folder + bilingual `README.txt` into `<work_dir>/releases/<skin_name>_wtlive.zip`.
6. Remind the user to select the skin in War Thunder's hangar and press `Alt + F9` to hot-reload (and that any future tweaks only need editing `skin_spec.json`).

## Step 7 (Aircraft Add-On): Custom 3D Missiles, Drop Tanks, Pods & Guided Bombs (`paint_wt_ordnance.py`)

Whenever the user wants custom coordinated missiles, drop tanks, targeting pods, or guided bombs for an aircraft (either during a new build OR incrementally added to an existing deployed aircraft skin without re-baking the fuselage), use [paint_wt_ordnance.py](./scripts/paint_wt_ordnance.py):

1. **Auto-Discover, Unpack from `aces.grp` & Generate `ordnance_spec.json`**:
   ```powershell
   python ./scripts/paint_wt_ordnance.py --init-spec --unit <unit_id> --blueprint <design_blueprint.json> --skin-name <skin_name> --style itasha_theme --stencil-prefix "<NAME>" [--wrap-image <art.jpg>] [--filter mica,magic,drop_tank] --out ordnance_spec.json
   ```
   - Automatically discovers every missile/drop-tank/pod/bomb from `aces.vromfs.bin:gamedata/flightmodels/<unit_id>.blk`, unpacks LOD 0 glTF + native `_c`/`_n` from `aces.grp`, measures cylindrical body radius vs cruciform fin radius, and captures the **real independent `_c` and `_n` prefixes** (solving mismatches like `us_aim_120b_missile_c*` + `us_aim_120_missile_n*`, or `fr_mbda_mica_em_missile` using `fr_mbda_mica_ir_missile_c*`).
   - Built-in 4 ordnance styles: `itasha_theme`, `racing_astral`, `tactical_stencil`, `stealth_mecha`.
2. **3D Cylindrical Bake, Native-Normal PBR & Multi-Ordnance Showcase Preview (Before Deploying)**:
   ```powershell
   python ./scripts/paint_wt_ordnance.py --spec ordnance_spec.json --render-preview
   ```
   - Bakes pixel-exact 3D cylindrical `(t, θ)` color rings, dual-sided non-mirrored stencil text & wrap emblems, radial cruciform fins/tips, preserves IR optical seeker glass & native rivet normals, and renders a multi-ordnance showcase board (`<skin_name>_ordnance_showcase.png`) without touching `UserSkins`.
3. **Confirmed Incremental DX9 Deployment (Merges into Aircraft `.blk`)**:
   ```powershell
   python ./scripts/paint_wt_ordnance.py --spec ordnance_spec.json --deploy --skin-dir "<UserSkins/skin_name>"
   ```
   - Writes clean DX9 `A8R8G8B8` (`Alpha=255`) ordnance `.dds` files and safely merges `replace_tex{}` blocks into `<unit_id>.blk` via `merge_skin_blk_entries()` without disturbing existing aircraft entries.

- Ground format & 12-preset reference: [wt_dds_pbr_spec.md](./references/wt_dds_pbr_spec.md)
- Aircraft/Helicopter empirically calibrated guide: [aircraft_dds_spec.md](./references/aircraft_dds_spec.md)
- *(Optional advanced visual tool for users who want interactive drag-and-drop slot planning or a live PBR shader simulator: [resources/handbook.html](./resources/handbook.html).)*
