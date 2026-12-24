# War Thunder Aircraft & Helicopter Custom Skin Specification (`--vehicle-type air`)

Air vehicles in War Thunder differ from ground vehicles in texture naming, Alpha channel semantics, and damage-state slots.

## 1. Key Differences vs. Ground Vehicles

| Property | Ground Vehicles (`ground`) | Aircraft & Helicopters (`air`) |
| :--- | :--- | :--- |
| Primary Albedo Suffix | `*_c.dds` | `*_a.dds` (modern jets / most aircraft) or `*_c.dds` (legacy) |
| Albedo Alpha Channel | **Must be `0`** (overrides tiled tank camo) | **Must be `255`** (opaque; `Alpha=0` can cause transparency/alpha-test issues) |
| Damage Texture Slots | Handled dynamically by decal/burn overlays | Explicit `*_a_dmg.dds` and `*_n_dmg.dds` slots (optional but recommended for clean damage states) |
| Normal / PBR Layout | `_n.dds` BGRA: `B=Met, G=Ny, R=Smooth, A=Nx` | Same Dagor `_n.dds` BGRA layout (`B=Met, G=Ny, R=Smooth, A=Nx`) |
| Unpack Source Path | `content/.../tanks/<unit_id>.grp` | `content/.../aircrafts/<unit_id>.grp` |

## 2. Export Usage with `wt_skin_toolkit.py`

1. Always pass `vehicle_type="air"` to `write_dx9_dds()` so Albedo Alpha is written as `255`:
   ```python
   write_dx9_dds(albedo_rgb, out_path, vehicle_type="air")
   ```
2. Generate `<unit_id>.blk` with optional `_dmg` slot replacement:
   ```python
   write_skin_blk(skin_dir, unit_id, tex_prefixes=["f_16c"], vehicle_type="air", include_dmg=True)
   ```
   - If you do not want custom bullet-hole textures, you can duplicate your clean `_a.dds` / `_n.dds` (or composite bullet holes onto `_a_dmg.dds`) so damaged wings do not revert to the stock military grey texture.
3. **Canopy Glass & Intake Grilles**: Never include glass/canopy material slots (`glass`, `cockpit_glass`, `canopy`) in opaque fuselage bake meshes. Inspect `SLOT_GROUPS` in `vehicle_profile.json` first.
4. **Wing & Tail Projection Tips**:
   - Project top wing/fuselage artwork along `+Z` (top-down) and side fuselage artwork along `±Y`.
   - Always check `uv_overlap` in `vehicle_profile.json` because rudder/vertical stabilizers and intake pylons frequently share mirrored UVs on aircraft models.
