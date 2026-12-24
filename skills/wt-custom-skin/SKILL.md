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

1. Identify the **exact War Thunder unit ID** (distinguish variants such as `it_freccia` vs `it_freccia_hitfist_ows`) and its internal `"model"` name inside `tankmodels/<unit_id>.blk` or `flightmodels/<unit_id>.blk`.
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

## Step 2: Single-Command Unpack, 3D Diagnostic & Pre-Bake

Run [prep_wt_vehicle.py](./scripts/prep_wt_vehicle.py) to unpack LOD 0 glTF + raw textures, auto-parse `UserSkins/template_<unit>/<unit>.blk` if present (handling both `replace_tex` and `set_tex` blocks, exact `_c`/`_a` suffix, multi-addon armor `*_add`/`*_trophy`/`*_sep*`, national camo-tile fallback, ground accessories, alpha-sensitive `net_*`/`optic_glass*`, and aircraft pylon/drop-tank slots), group **all** material slots, render a vehicle-type-specific 4-view reference sheet, measure UV mirror overlap, auto-cluster wheel axles + pre-bake native-aspect 4K/2K 3D AO & edge bevels for body/turret/gun/addons (ground) or pre-bake 6 aircraft zone masks + `air_mech_protect.png` (air), and emit `vehicle_profile.json`:
```powershell
python ./scripts/prep_wt_vehicle.py --unit <unit_id> --model <model_name> --vehicle-type ground
python ./scripts/prep_wt_vehicle.py --unit <unit_id> --model <model_name> --vehicle-type air [--template-dir <UserSkins/template_unit>]
```
*(Add `--skip-unpack` or `--skip-ao` for fast re-runs.)*

## Step 3: Author High-Resolution Artwork Panels

- Preserve native artwork aspect ratios (no stretching) and blend edges via `wt_skin_toolkit.radial_soft_mask()`.
- Inspect `raw_4view.png` from Step 2 to keep faces and typography clear of grilles (`net_*`), external AC/storage boxes, and sharp hull bevels.
- Apply unified shadow/highlight color grading across multi-face panels anchored to the `*_blueprint.json` palette so all sides share one cohesive atmosphere.

## Step 4: Pixel-Exact Blender Cycles GPU 3D Baking

Use `dsh-blender` MCP (`blender_run(action="submit", kind="headless", engine="CYCLES", gpu=true)`) or headless `blender -b`:
- Load colors directly via `wt_skin_toolkit.load_design_blueprint("<blueprint.json>")` so main armor, secondary split panels, dark frame, accent stripes, and 4-layer radial wheel/hub colors match the approved concept board 1:1.
- Always use `ShaderNodeNewGeometry.Position` / `Normal` (never Vertex Colors) for crisp 4K panel splits, geometric stripes, splinter camo polygons, turret astrolabe rings, and radial 3D wheel/hub rings (`r_min` from `detected_wheels` in `vehicle_profile.json`).
- Set `scene.view_settings.view_transform = 'Standard'` during color baking.
- Bake 3-channel physical masks (`body_phys_msk.png`: `R`=matte rubber/fabric, `G`=forged metal hub, `B`=mirror chrome rings/trim).
- See [blender_3d_pitfalls.md](./references/blender_3d_pitfalls.md) for all Blender & GPU gotchas.

## Step 5: Multi-Zone PBR Synthesis & 6-View Preview (Before Game Deployment)

Import [wt_skin_toolkit.py](./scripts/wt_skin_toolkit.py) in your compose script:
1. Isolate UVs:
   - Ground: `isolate_projection_masks()` (mirrors + wheel/hub bleed).
   - Aircraft: `isolate_aircraft_projection_masks()` (6 zones: Top Planform, Bottom Belly, Left/Right Tails, Left/Right Fuselage + mechanical bay/nozzle protection `air_mech_protect.png`), preserve aviation seams via pure normal-map seams or `extract_aircraft_panel_lines()`, and blend native `raw_c` back inside `air_mech_protect.png`.
2. Super-resolve textures matching each slot's native aspect ratio (Ground: Body `4096²`, Turret `4096²` for 1:1 MBTs or `4096×2048` for 2:1 vehicles, Gun & Addons `2048²`/`2048×1024`; Aircraft: Airframe `4096²` or `8192²`) and composite 3D AO + micro-rivets + edge bevels via `apply_3d_ao_and_edge(..., preset=bp["pbr_calibrated"])`.
3. Save final preview PNGs to workspace `final_png/` and run [render_wt_6view.py](./scripts/render_wt_6view.py) inside Blender GPU (`--gloss` for polished/metallic skins):
   ```powershell
   blender -b --python ./scripts/render_wt_6view.py -- --profile <vehicle_profile.json> --final-dir <final_png_dir> --out-dir <render_dir> --out-blend <inspect.blend> --gloss
   ```
4. Inspect the rendered `3×2` contact sheet and close-up angles with `read_file` to fix any defects (zero white bleed on tire lugs, zero wheel/hub UV bleed, zero leading-edge bleed, zero mirrored text).
5. Present the Stage C **6-View Preview + Refinement Menu** to the user **without writing to `UserSkins` yet** (unless the user explicitly requested direct deployment).

## Step 6: Confirmed DX9 Deployment to `UserSkins` & Hot-Reload

Once the user confirms satisfaction with the 6-view preview (or requests immediate export):
1. Reconstruct `_n.dds` from unpacked `*_n_normal.png` via `build_normal_dds_from_preset(..., preset=bp["pbr_calibrated"], mech_preserve_mask=...)`.
2. Coordinate secondary/external textures:
   - Ground: `generate_ground_accessory_textures()` + national camo-tile fallback (`us_camo_olive*` etc.), while protecting `net_*` / `optic_glass*` cutouts (`alpha_mask=...`).
   - Aircraft: `generate_aircraft_store_textures()` + `clean_air_detail=True` in `write_skin_blk()`.
3. Export ONLY clean `.dds` (128-byte classic DX9 `A8R8G8B8`) and `.blk` files into `UserSkins/<skin_folder>/` — **never copy preview PNGs or concept boards into `UserSkins`**.
4. Remind the user to select the skin in War Thunder's hangar and press `Alt + F9` to hot-reload (and that any future tweaks can still be done anytime via chat).
- Ground format & 12-preset reference: [wt_dds_pbr_spec.md](./references/wt_dds_pbr_spec.md)
- Aircraft/Helicopter empirically calibrated guide: [aircraft_dds_spec.md](./references/aircraft_dds_spec.md)
- *(Optional advanced visual tool for users who want interactive drag-and-drop slot planning or a live PBR shader simulator: [resources/handbook.html](./resources/handbook.html).)*
