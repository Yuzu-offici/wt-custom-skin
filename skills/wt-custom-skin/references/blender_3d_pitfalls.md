# Blender 3D Baking & Windows PowerShell Pitfalls

## 1. Blender & `dsh-blender` MCP Rules

1. **Never call `bpy.ops.wm.read_factory_settings()` in a live GUI session**:
   - It resets Blender preferences and unloads the `DSH Blender Bridge` addon, immediately dropping the WebSocket session.
   - Run heavy glTF imports, 4K Cycles bakes, and 6-view renders via headless jobs (`blender_run(action="submit", kind="headless", engine="CYCLES", gpu=true)` or CLI `blender -b`).
2. **Do not pass `bootstrap=false` to `blender_run(gpu=true)`**:
   - The GPU prelude expects the bootstrap module (`_dsh_boot`). Leave `bootstrap=true` (default) and explicitly pass `engine="CYCLES"`.
3. **Color Management Separation**:
   - Use `scene.view_settings.view_transform = 'Standard'` for color/projection baking (preserves exact sRGB palette values).
   - Switch to `scene.view_settings.view_transform = 'AgX'` for 6-view preview rendering.
4. **Multi-Slot Texture Ownership**:
   - One main texture often spans multiple non-contiguous material slots (e.g., `BODY = {0, 14}`, `GUN = {6, 13}`). Always read `primary_groups` / `slot_groups` from `vehicle_profile.json` instead of assuming `slot[0]`.

## 2. Precision Baking Rules (Zero Jaggies, Zero Bleed, Zero White Tire Tops)

1. **Never use Vertex Colors for paint boundaries**:
   - Long hull/barrel triangles create sawtooth jaggies. Use `ShaderNodeNewGeometry.Position` and `Normal` inside Cycles Emission baking for pixel-exact 4K masks.
2. **Mandatory Mirror & Wheel UV Isolation**:
   - Always bake `body_lfull.png`, `body_rfull.png`, and `body_phys_msk.png`, then run `wt_skin_toolkit.isolate_projection_masks()` so shared bolts, front ERA blocks, and roadwheels/hubs never catch inverted text or rear-door bleed.
3. **3D Radial Cylindrical Wheel/Hub Masking**:
   - Flat `Z < threshold` cuts miss the highest 5–6 cm of tire lugs (causing white tread bleed), and flat `Z in [a, b]` hub cuts draw horizontal stripes across the rubber sidewall.
   - Always measure exact axle centers `(Xc_i, Zc)` and outer radius `R_tire` (automated by `prep_wt_vehicle.py`), then evaluate `r_min = min_i(sqrt((X - Xc_i)^2 + (Z - Zc)^2))` in Shader Nodes:
     - `r_min <= R_tire + 0.025` → 360° matte black rubber (`R=46, B=4`), metallic bevels masked out;
     - Concentric inner rings (`r_min < R_hub`) → forged metal hub (`R=214, B=148`) + mirror chrome/accent lip rings (`R=238, B=234`).
4. **Physical Occlusion Checks**:
   - Check `raw_4view.png` before placing portraits or text to avoid `net_*` radiator grilles, external AC cages, and sharp hull bevel cuts.

## 3. Windows PowerShell 5.1 & Python Rules

1. **Avoid Read-Only System Python**: Use the Blender-bundled Python discovered by `wt_env.py` (pre-equipped with Pillow/NumPy/OpenCV and full disk write permissions).
2. **Script Files over Nested `-c` Quotes**: PowerShell 5.1 easily misparses complex nested quotes/braces in inline Python commands; write `.py` files for anything beyond 2 lines.
3. **Pillow Alpha Handling**: Never resize an RGBA image whose Alpha is `0` (premultiplication zeroes RGB to black). Keep compositing strictly in RGB and apply `Alpha=0` only inside `write_dx9_dds()`.
