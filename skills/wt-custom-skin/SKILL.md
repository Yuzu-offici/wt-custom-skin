---
name: wt-custom-skin
description: >-
  End-to-end 3D precision pipeline for creating War Thunder ground and air vehicle custom skins (UserSkins) using image-driven style & palette derivation, wt-unpack, Blender Cycles GPU 3D projection/AO baking, 8 livery styles x 12 declarative multi-zone PBR _n.dds presets (including aircraft-calibrated presets, panel lines, pylon/drop-tank matching & global scratch removal), and classic DX9 A8R8G8B8 export.
  Use whenever the user provides reference artwork or asks to design, unpack, paint, polish, refine wheels/tires, pick a livery/PBR style, generate a concept board, or build a War Thunder custom skin / itasha / camouflage for any tank, IFV, wheeled vehicle, aircraft, or helicopter.
---

# War Thunder 3D Precision Custom Skin Pipeline (`wt-custom-skin`)

End-to-end workflow for building high-precision War Thunder `UserSkins` from native LOD 0 3D models via **Image-Driven Style & Palette Derivation (`analyze_ref_style.py`)** + `wt-unpack` + Blender 4.x Cycles GPU + **8 Livery Styles × 12 Declarative PBR Presets** + classic DX9 `A8R8G8B8` DDS export.

## Step 0: Environment Preflight (Zero Hardcoded Paths)

Run the environment doctor first whenever starting on a new machine or workspace:
```powershell
python ./scripts/wt_env.py --doctor
```
- `wt_env.py` automatically checks CLI flags → env vars (`WT_GAME_DIR`, `WT_WORK_DIR`, `WT_BLENDER_EXE`, `WT_UNPACK_EXE`) → `config.json` → Steam `libraryfolders.vdf` & OS Blender paths.
- On Windows, prefer running Pillow/NumPy/OpenCV helper scripts with `blender_python` reported by `wt_env.py` if the system Python is read-only.

## Step 1: Confirm Target Vehicle & Design Style/Palette (Image-Driven or Menu Pick)

1. Identify the **exact War Thunder unit ID** (distinguish variants such as `it_freccia` vs `it_freccia_hitfist_ows`) and its internal `"model"` name inside `tankmodels/<unit_id>.blk` or `flightmodels/<unit_id>.blk`.
2. **Mode A — Player Provides 1–4 Reference Images (Image-Driven Auto Design, Preferred when images are given)**:
   - Run [analyze_ref_style.py](./scripts/analyze_ref_style.py) or [make_concept_board.py](./scripts/make_concept_board.py) with `--style auto --pbr-preset auto`:
     ```powershell
     python ./scripts/make_concept_board.py --ref img1.jpg [img2.jpg ...] --style auto --pbr-preset auto --out concept_board.png
     ```
   - Automatically analyzes visual DNA (brightness, saturation, warm/cool balance, dark ratio, edge complexity) in CIELAB/HSV, assigns **5 vehicle-ready engineering color roles** (`primary_base`, `secondary_panel`, `dark_frame`, `accent_stripe`, `trim_highlight` — automatically avoiding portrait skin tones on main armor) + **4-layer wheel/tire colors**, calibrates `edge_col`, recommends **Top-3 (Style × PBR) proposals (A/B/C)**, renders the `1920×1080` concept board, and saves `*_blueprint.json`.
   - Present the board & Top-3 proposals to the user so they can accept Plan A, switch to B/C, or override with any custom Style × PBR combination while keeping the image-derived palette.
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

## Step 5: Multi-Zone PBR `_n.dds` Synthesis & DX9 Export

Import [wt_skin_toolkit.py](./scripts/wt_skin_toolkit.py) in your compose script:
1. Isolate UVs:
   - Ground: `isolate_projection_masks()` (mirrors + wheel/hub bleed).
   - Aircraft: `isolate_aircraft_projection_masks()` (6 zones: Top Planform, Bottom Belly, Left/Right Tails, Left/Right Fuselage + mechanical bay/nozzle protection `air_mech_protect.png`), multiply aviation seams via `extract_aircraft_panel_lines()`, and blend native `raw_c` back inside `air_mech_protect.png` (gear bays & exhaust nozzles).
2. Super-resolve textures matching each slot's native aspect ratio (Ground: Body `4096²`, Turret `4096²` for 1:1 MBTs or `4096×2048` for 2:1 vehicles, Gun & Addons `2048²`/`2048×1024`; Aircraft: Airframe `4096²` or `8192²`) and composite 3D AO + high-frequency micro-rivets + edge bevels via `apply_3d_ao_and_edge(..., preset=bp["pbr_calibrated"])`.
3. Reconstruct `_n.dds` from unpacked `*_n_normal.png` via `build_normal_dds_from_preset(..., preset=bp["pbr_calibrated"], mech_preserve_mask=...)`.
4. Coordinate secondary/external textures:
   - Ground: generate role-matched accessories (canvas bags, ammo boxes, jerrycans, MGs, tracks) and national camo-tile fallback (`us_camo_olive*` etc.) via `generate_ground_accessory_textures()`, while protecting `net_*` / `optic_glass*` cutouts (skip or preserve original Alpha via `write_dx9_dds(..., alpha_mask=...)`).
   - Aircraft: generate matching pylons/drop tanks/pods via `generate_aircraft_store_textures()` and enable `clean_air_detail=True` in `write_skin_blk()` to remove stock metallic scratch tiling (`aircraft_normal_detail_n*` / `aircraft_metal_detail_c*`).
5. Export classic 128-byte DX9 `A8R8G8B8` DDS via `write_dx9_dds(..., vehicle_type="ground"|"air", alpha_mask=...)` and generate `<unit_id>.blk` (plus optional variant BLKs) via `write_skin_blk(..., block_type="both" if parsed["uses_set_tex"] else "replace_tex", use_camo_param=parsed["uses_camo_param"])`.
- Ground format & 12-preset reference: [wt_dds_pbr_spec.md](./references/wt_dds_pbr_spec.md)
- Aircraft/Helicopter empirically calibrated guide: [aircraft_dds_spec.md](./references/aircraft_dds_spec.md)

## Step 6: BBox-Adaptive 6-View Verification & Delivery

Run [render_wt_6view.py](./scripts/render_wt_6view.py) inside Blender GPU (`--gloss` for polished/metallic skins):
```powershell
blender -b --python ./scripts/render_wt_6view.py -- --profile <vehicle_profile.json> --final-dir <final_png_dir> --out-dir <render_dir> --out-blend <inspect.blend> --gloss
```
Inspect the rendered `3×2` contact sheet and close-up angles with `read_file` before handoff:
- Zero white bleed on top tire lugs, zero wheel/hub UV bleed;
- Clean readable text with no mirror reversal or grille/box occlusion;
- Remind the user to press `Alt + F9` in the War Thunder hangar to hot-reload.

For an interactive visual walkthrough, local drag-and-drop image color analyzer, style mixer, and live PBR simulator, open [resources/handbook.html](./resources/handbook.html).
