# War Thunder Custom Skin Plugin Rules

When creating or modifying War Thunder `UserSkins` through the `wt-custom-skin` plugin, enforce these non-negotiable rules:

1. **DX9 `A8R8G8B8` Only**: Never export `DX10` extended-header DDS (e.g., `BC7_UNORM`) for War Thunder `UserSkins`. Always use 128-byte classic DX9 `A8R8G8B8` (`BGRA` memory order) via `wt_skin_toolkit.write_dx9_dds()`.
2. **Ground vs. Air Alpha**:
   - Ground vehicles (`ground`): `_c.dds` MUST set `Alpha=0` (100% custom skin, prevents default tiled camouflage bleed).
   - Aircraft/helicopters (`air`): `_a.dds` / `_c.dds` MUST set `Alpha=255` (and replace `_dmg` slots when requested).
3. **Always Replace `_n.dds`**: Never ship a custom `_c.dds` paired with the game's default `_n` (causes dirty oil/scratch blotches under sunlight). Reconstruct `_n.dds` from unpacked `*_n_normal.png` using `build_normal_dds_from_preset()`.
4. **Pixel-Exact Baking & UV Isolation**:
   - Never use Vertex Colors for camouflage/panel splits (causes jagged triangles on large polygons). Use `ShaderNodeNewGeometry.Position` / `Normal` baking.
   - Always isolate shared/mirrored UV islands and wheel/hub UVs with `isolate_projection_masks()` before compositing artwork.
   - For wheeled vehicles, measure exact 3D axle centers and apply radial cylindrical masks (`r_min`) so tire treads remain low-gloss rubber with zero white top-tread bleed.
5. **Blender Session Safety**:
   - Never call `bpy.ops.wm.read_factory_settings()` inside a live GUI Blender session (it unloads the bridge addon). Run heavy imports, 4K Cycles baking, and 6-view renders in headless Blender or `dsh-blender` GPU jobs (keeping default `bootstrap=true` and `engine="CYCLES"`).
6. **Zero Hardcoded Paths**: Resolve War Thunder, Blender, and `wt-unpack` locations via `scripts/wt_env.py` (`--doctor` first if paths are uncertain).
