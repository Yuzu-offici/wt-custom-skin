# War Thunder Custom Skin Plugin Rules

When creating or modifying War Thunder `UserSkins` through the `wt-custom-skin` plugin, enforce these non-negotiable rules:

1. **DX9 `A8R8G8B8` Only**: Never export `DX10` extended-header DDS (e.g., `BC7_UNORM`) for War Thunder `UserSkins`. Always use 128-byte classic DX9 `A8R8G8B8` (`BGRA` memory order) via `wt_skin_toolkit.write_dx9_dds()`.
2. **Ground vs. Air Alpha, Cutout Preservation & Real Suffix Detection**:
   - Ground vehicles (`ground`): armor `_c.dds` MUST set `Alpha=0` (100% custom skin, prevents default tiled camouflage bleed). **Exception**: cutout meshes (`net_*`, camouflage nets) and `optic_glass*` carry native transparency in Alpha — never force `Alpha=0` on them; either skip replacing them or pass original Alpha via `write_dx9_dds(..., alpha_mask=...)`.
   - Complex modern MBTs (`*_add`, `*_trophy`, `*_sep*`, `*_blade`): always parse `template_<unit>/<unit>.blk` (`parse_template_blk()`) to cover multi-addon armor, national camo-tile fallback (`us_camo_olive*` etc.), role-matched accessories (`generate_ground_accessory_textures()`), and `set_tex` / `param:t="camo_skin_tex"` blocks (`write_skin_blk(..., block_type="both")`).
   - Aircraft/helicopters (`air`): Albedo DDS MUST set `Alpha=255`. **Never hardcode `_a*` for modern jets**: modern aircraft (F/A-18, F-35, JAS-39, Su-30, F-2A, etc.) use `*_c*` + `*_n*` (only legacy WWII aircraft use `*_a*`). Always resolve exact `from` prefixes & suffixes from `template_<unit>/<unit>.blk` (`parse_template_blk()`) or `vehicle_profile.json`.
3. **Always Replace `_n.dds` (and Clear Aircraft Global Scratch Details)**:
   - Never ship a custom Albedo paired with the game's default `_n` (causes dirty oil/scratch blotches under sunlight). Reconstruct `_n.dds` from unpacked `*_n_normal.png` using `build_normal_dds_from_preset()`.
   - For clean/itasha/gloss aircraft skins, also enable `clean_air_detail=True` in `write_skin_blk()` to neutralize `aircraft_normal_detail_n*` & `aircraft_metal_detail_c*` global scratch overlays, and coordinate external pylons/drop tanks via `generate_aircraft_store_textures()`.
4. **Pixel-Exact Baking, UV Isolation & Aircraft Mechanical Protection**:
   - Never use Vertex Colors for camouflage/panel splits (causes jagged triangles on large polygons). Use `ShaderNodeNewGeometry.Position` / `Normal` baking.
   - Ground: isolate mirrored & wheel UVs via `isolate_projection_masks()`, and apply 3D radial cylindrical axle masks (`r_min`) so tire treads stay matte rubber with zero white bleed.
   - Aircraft: isolate 6 aircraft zones (top planform, bottom belly, left/right tails, left/right fuselage) via `isolate_aircraft_projection_masks()`, preserve aviation panel lines (`extract_aircraft_panel_lines()`), protect landing gear bays/nozzles via `air_mech_protect.png` (`mech_preserve_mask`), and never paint canopy glass slots.
5. **Blender Session Safety**:
   - Never call `bpy.ops.wm.read_factory_settings()` inside a live GUI Blender session (it unloads the bridge addon). Run heavy imports, 4K Cycles baking, and 6-view renders in headless Blender or `dsh-blender` GPU jobs (keeping default `bootstrap=true` and `engine="CYCLES"`).
6. **Zero Hardcoded Paths**: Resolve War Thunder, Blender, and `wt-unpack` locations via `scripts/wt_env.py` (`--doctor` first if paths are uncertain).
7. **Preview-Before-Deploy & Clean `UserSkins` Hygiene**:
   - **Never copy 6-view preview renders, concept boards, or debug PNGs into War Thunder's `UserSkins/<skin>/` directory** — the game folder may ONLY contain `.dds` textures and `.blk` config files. Keep all renders and concept boards strictly in the workspace (`renders/`) or conversation artifact folder.
   - **Preview before deploying**: After rendering the 6-view 3D preview (`render_wt_6view.py`), present the preview and an explicit refinement menu FIRST; do NOT write final `.dds`/`.blk` into `UserSkins/<skin>/` until the user confirms satisfaction (unless the user explicitly instructed direct deployment upfront).
8. **Clear 3-Stage Player Guidance (Plain Language)**:
   - On first request or when user inputs are incomplete, proactively tell the user in plain language: (a) they can upload 1–6 images and assign specific zones (highlight that in 3rd-person gameplay, ground players most often see the **rear engine deck & turret rear**, while air players most often see the **dorsal wings & vertical tail**); (b) if multiple images have conflicting palettes, specify one palette anchor (`--palette-anchor`) so extra images stay decal-only with edge color blending; (c) any detail can be refined via natural-language instructions after seeing the 6-view preview.
   - Do NOT push `handbook.html` aggressively during normal chat — treat the interactive multi-image slot mapper inside `handbook.html` as an optional advanced tool for users who ask for visual layout controls.
