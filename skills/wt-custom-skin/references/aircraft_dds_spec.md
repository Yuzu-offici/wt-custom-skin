# War Thunder Aircraft & Helicopter Custom Skin Specification (`--vehicle-type air`)

Empirically calibrated against 5 real War Thunder aircraft UserSkins (F/A-18D, JAS-39C, F-35A/I, Su-30SM2 8K, F-2A).

## 1. Critical Differences vs. Ground Vehicles (In-Game Verified)

| Property | Ground Vehicles (`ground`) | Aircraft & Helicopters (`air`) |
| :--- | :--- | :--- |
| Primary Albedo Suffix | `*_c.dds` | **Modern jets use `*_c*` + `*_n*`** (verified on F/A-18, F-35, JAS-39, Su-30, F-2A); only legacy/WWII props use `*_a*`. Always parse `template_<unit>/<unit>.blk` or `vehicle_profile.json` instead of guessing! |
| Albedo Alpha Channel | **Must be `0`** | **Must be `255`** (verified `A[255..255]` across all 5 aircraft samples) |
| Texture Resolution | 4K Body + 4K×2K Turret | Single unified **4096×4096** (65,536 KB DX9 `A8R8G8B8`) or **8192×8192** (optional DX9 DXT1 `_c` / DXT5 `_n`) covering wings, fuselage, tails, bays, and nozzles |
| Global Detail Scratch Layer | Not used | Shaders tile `aircraft_normal_detail_n*`, `aircraft_normal_detail_lo_n*`, `aircraft_metal_detail_c*`, `aircraft_metal_scratch_detail_c*` globally — must override with `clean_air_detail=True` for clean/gloss/itasha jets |
| External Stores / Pylons | N/A | Pylons (`*_pylon*`), drop tanks (`*_drop_tank*`), targeting pods (`*_pod*`), launchers & missiles have separate texture slots — generate matching textures via `generate_aircraft_store_textures()` |
| Primary Visual Surfaces | 4 faces (Front/Rear/Left/Right) | **6 aircraft zones**: Top Planform (`+Z` dorsal + wings), Bottom Belly (`-Z`), Left/Right Vertical Tails (`±Y` rear high-Z), Left/Right Fuselage Sides (`±Y` forward/intake) |
| Mechanical Interior Protection | Wheels / tires | **Must protect landing gear bays, exhaust nozzles, intake interiors, and canopy glass** via `air_mech_protect.png` & `mech_preserve_mask` so bays/nozzles never get painted like solid plastic |
| Multi-Variant `.blk` | 1 `.blk` per unit | Aircraft families often share one texture set across multiple `.blk` files (e.g. `f_2a.blk` + `f_2a_adtw.blk`) and `from` prefixes may differ from `unit_id` (e.g. `saab_jas39c_hungary_c*` inside `saab_jas39c_thailand.blk`) |

---

## 2. Aircraft-Calibrated PBR Presets (`wt_skin_toolkit.PBR_PRESETS`, WT Live 20-Skin Calibrated)

Empirical telemetry across the top 10 most-downloaded WT Live aircraft skins (F-4, F-15, F-14, MiG-21, F/A-18, Su-33, CL-13 Sabre) proves painted airframes use pure dielectric paint (`B=0`) with satin smoothness (`R=102..145`), while bare aluminum uses brushed satin metal (`R=66..91, B=197..211`) contrasted against matte painted markings (`B=0..4`):

| Preset ID | 中文名称 | `base (R/B)` | `art (R/B)` | `dark/radome` | `metal/nozzle` | Best For |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `air_itasha_silk` | 航空丝缎痛机漆 | `138 / 0` | `146 / 0` | `72 / 0` | `212 / 224` | 痛机 / 纪念涂装（对标 WT Live 前五痛机实测，高空阳光不过曝、立绘通透不灰脸、雷达罩哑光、尾喷口裸金属） |
| `air_stealth_ram` | 五代机吸波隐身 | `104 / 14` | `128 / 0` | `74 / 4` | `206 / 220` | F-35 / J-20 / Su-57 / F/A-18 / 现代低可视数码迷彩 |
| `bare_aluminum` | 拉丝原铝蒙皮 | `82 / 204` | `76 / 2` | `48 / 0` | `128 / 224` | 冷战银翼喷气机 / 二战裸金属战机（对标 8K 哈特曼佩刀，分板微色差 × 哑光涂漆识别带） |

---

## 3. Recommended Aircraft Workflow with `wt_skin_toolkit.py`

1. **Preprocess & Parse Official Template**:
   - Have the user click the wand icon in War Thunder hangar once (or pass `--template-dir`), then run:
     ```powershell
     python ./scripts/prep_wt_vehicle.py --unit f_2a --model f_2a --vehicle-type air
     ```
   - Automatically parses `UserSkins/template_<unit>/<unit>.blk` (capturing exact `from` prefixes, `_c` vs `_a` suffix, and all pylon/drop-tank/missile slots), excludes canopy glass/cockpit/flame slots, renders 4-view including **Top Planform & Bottom Belly**, and pre-bakes 6 aircraft zone masks + `air_mech_protect.png`.
2. **Isolate 6 Aircraft Zones & Preserve Panel Lines / Mechanical Bays**:
   - Use `isolate_aircraft_projection_masks(m_top, m_bottom, m_tail_l, m_tail_r, m_side_l, m_side_r, m_lfull, m_rfull, mech_protect=mech)` to prevent top/belly bleed and mirrored tail text.
   - Multiply `extract_aircraft_panel_lines(raw_c, raw_n)` onto painted exterior panels to retain crisp aviation panel seams, rivets, and access hatches.
   - Blend `raw_c` back in `mech_protect` regions (landing gear bays, exhaust nozzles, deep intakes).
3. **Export Clean Albedo, Multi-Zone `_n.dds`, Stores & Detail Overrides**:
   ```python
   write_dx9_dds(final_rgb, out_c, vehicle_type="air")  # Alpha=255
   build_normal_dds_from_preset(
       norm_png, mr_png, out_n, (4096, 4096),
       preset="air_itasha_silk",
       art_mask=art_union,
       mech_preserve_mask=mech_protect,
   )
   store_pairs = generate_aircraft_store_textures(
       skin_dir, tpl["store_prefixes"], base_rgb=bp["colors_rgb"]["primary_base"],
       accent_rgb=bp["colors_rgb"]["accent_stripe"], pbr_preset="air_itasha_silk"
   )
   write_skin_blk(
       skin_dir, unit_id,
       vehicle_type="air",
       albedo_suffix=tpl["albedo_suffix"],
       replace_pairs=[(f"{tpl['airframe_from_prefix']}_{tpl['albedo_suffix']}*", f"{unit_id}_c.dds"),
                      (f"{tpl['normal_from_prefix']}_n*", f"{unit_id}_n.dds")] + store_pairs,
       clean_air_detail=True,
       use_camo_param=tpl["uses_camo_param"],
   )
   ```
4. **Verify All 6 Aircraft Views (Including Top Planform & Bottom Belly)**:
   - Run `render_wt_6view.py` — automatically switches to the 6-view aircraft camera rig with `BellyStudioLight` and skips canopy glass slots.
