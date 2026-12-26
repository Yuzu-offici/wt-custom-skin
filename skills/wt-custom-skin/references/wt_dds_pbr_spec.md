# War Thunder Ground Vehicle DDS Binary & Multi-Zone PBR Specification

## 1. Mandatory DX9 Binary Format (In-Game Verified)

1. **No `DX10` Extended Header**: War Thunder ground `UserSkins` silently rejects `BC7_UNORM` (`fourcc=DX10`). Always output **128-byte classic DX9 uncompressed `A8R8G8B8` DDS**:
   - `dwSize=124`, `dwFlags=0x2100F`, `pf_flags=0x41` (`DDPF_RGB | DDPF_ALPHAPIXELS`), `fourcc=0`, `dwRGBBitCount=32`, masks `(0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)`.
   - Full DX9 Mipmap Chain (`generate_mipmaps=True`, default): sets `dwMipMapCount=N` down to `1×1` and `caps1=0x401008` (`DDSCAPS_COMPLEX | DDSCAPS_TEXTURE | DDSCAPS_MIPMAP`), byte-verified against top WT Live skins to eliminate far-distance pinstripe and digital-pixel shimmering (pass `generate_mipmaps=False` / `--no-mipmaps` for single-mip output).
   - Memory byte order is **`BGRA`**.
2. **`_c.dds` Alpha = `0` (Ground Vehicles)**:
   - Ground tank shaders use `_c.dds` Alpha as the default tiled camouflage blend factor (`0` = 100% custom skin, `255` = 100% covered by default camo).
3. **Always Replace `_n.dds`**:
   - Leaving stock `_n` causes weathered oil/scratch roughness patches to appear as grey blotches on dark or glossy custom paint in sunlight.

---

## 2. `_n.dds` BGRA Channel Layout & Unpacked Normal Mapping

| Byte Index | Channel | Physical Meaning | Source (`wt-unpack` PNG) |
| :--- | :---: | :--- | :--- |
| `bgra[:, :, 0]` | **B** | Metallic (`0` dielectric → `255` bare metal) | Rewritten per PBR zone (stock reference: `*_n_metal_rough.png` Blue) |
| `bgra[:, :, 1]` | **G** | Tangent Normal Y (4K rivets & welds) | Preserved from `*_n_normal.png` Green |
| `bgra[:, :, 2]` | **R** | Smoothness / Glossiness (`0` matte → `255` mirror) | Rewritten per PBR zone + 8% high-freq micro-relief from `255 - *_n_metal_rough.png` Green |
| `bgra[:, :, 3]` | **A** | Tangent Normal X (4K rivets & welds) | Preserved from `*_n_normal.png` Red |

Use `wt_skin_toolkit.check_normal_y_orientation()` to verify tangent normal validity before batch export.

---

## 3. Built-In 12 Declarative PBR Surface Presets (`wt_skin_toolkit.PBR_PRESETS`, WT Live 20-Skin Calibrated)

Each preset defines `(R=Smoothness, B=Metallic)` for 8 physical zones plus `ao_base`, `ao_art`, `gamma`, and `edge_strength`. All presets enforce dielectric character artwork (`art B = 0..6`) so anime faces/paint never turn metallic grey in sunlight.

| Preset ID | 中文名称 | 分类 | `base` | `accent` | `art` | `metal` | `hub` | `rubber` | `ao_base` / `edge` |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `gloss_porcelain` | 冰瓷钢琴清漆 | 高光清漆 | `196 / 10` | `198 / 38` | `202 / 4` | `234 / 232` | `204 / 148` | `42 / 2` | `0.38 / 0.14` |
| `gloss_metallic` | 豪华珠光金属 | 高光清漆 | `194 / 74` | `204 / 96` | `196 / 6` | `232 / 228` | `204 / 142` | `48 / 4` | `0.42 / 0.16` |
| `candy_clearcoat` | 糖果电镀清漆 | 高光清漆 | `224 / 108` | `228 / 128` | `212 / 6` | `242 / 238` | `220 / 182` | `40 / 2` | `0.35 / 0.16` |
| `ceramic_pastel` | 奶油釉面微光 | 高光清漆 | `176 / 4` | `182 / 10` | `184 / 0` | `216 / 212` | `188 / 108` | `44 / 2` | `0.32 / 0.10` |
| `air_itasha_silk` | 航空丝缎痛机漆 | 空战专用 | `138 / 0` | `156 / 12` | `146 / 0` | `212 / 224` | `182 / 168` | `40 / 2` | `0.36 / 0.08` |
| `air_stealth_ram` | 五代机吸波隐身 | 空战专用 | `104 / 14` | `132 / 28` | `128 / 0` | `206 / 220` | `138 / 96` | `36 / 2` | `0.46 / 0.11` |
| `anodized_titanium` | 阳极氧化钛金 | 金属机能 | `96 / 16` | `186 / 192` | `152 / 0` | `218 / 232` | `184 / 206` | `38 / 2` | `0.50 / 0.19` |
| `bare_aluminum` | 拉丝原铝蒙皮 | 金属机能 | `82 / 204` | `64 / 4` | `76 / 2` | `128 / 224` | `112 / 198` | `36 / 2` | `0.44 / 0.14` |
| `tactical_satin` | 机能半哑烤漆 | 金属机能 | `128 / 6` | `142 / 16` | `148 / 0` | `176 / 196` | `142 / 92` | `42 / 2` | `0.54 / 0.13` |
| `carbon_stealth` | 碳纤暗夜隐身 | 暗夜隐身 | `94 / 8` | `198 / 192` | `158 / 0` | `224 / 228` | `162 / 152` | `36 / 2` | `0.50 / 0.15` |
| `weathered_matte` | 写实军用哑光 | 写实战场 | `86 / 0` | `96 / 0` | `94 / 0` | `158 / 204` | `96 / 48` | `34 / 0` | `0.64 / 0.18` |
| `desert_dusty` | 沙尘战损重旧化 | 写实战场 | `54 / 0` | `64 / 0` | `72 / 0` | `138 / 186` | `76 / 36` | `28 / 0` | `0.70 / 0.22` |

---

## 4. Built-In 8 Livery Composition Styles (`wt_skin_toolkit.LIVERY_STYLES`)

Any livery style can be combined with its recommended PBR preset or mixed freely with any of the 12 PBR presets via `resolve_style_combo(style, pbr_preset)`:

| Style ID | 中文名称 | 默认推荐 PBR | 可选混搭 PBR | 核心视觉特征 |
| :--- | :--- | :---: | :--- | :--- |
| `itasha_clean` | 清透痛车 · 四面精裁 | `gloss_porcelain` | `ceramic_pastel`, `candy_clearcoat` | 四面角色精裁、大面积干净留白、柔和羽化 |
| `astral_elegance` | 星轨礼服 · 典雅几何 | `gloss_metallic` | `gloss_porcelain`, `carbon_stealth` | 炮塔星盘金环、对称斜切几何、香槟金细线 |
| `cyber_mecha` | 赛博机甲 · 工业铭文 | `anodized_titanium` | `tactical_satin`, `carbon_stealth` | 多边形分缝、警示斜纹、工业编号与冷银倒角 |
| `racing_livery` | 赛车拉花 · 竞速条纹 | `candy_clearcoat` | `gloss_porcelain`, `carbon_stealth` | 贯通竞速双条纹、赛号铭牌、撞色轮毂外唇环 |
| `splinter_camo` | 现代几何 · 碎裂迷彩 | `tactical_satin` | `weathered_matte`, `anodized_titanium` | 4K 逐像素无锯齿大折线碎裂迷彩、低可视标号 |
| `historical_realistic` | 历史写实 · 原厂战损 | `weathered_matte` | `desert_dusty`, `tactical_satin` | 考证军用底色、识别带与露钢棱边微旧化 |
| `stealth_blackgold` | 暗夜黑武士 · 极简黑金 | `carbon_stealth` | `gloss_metallic`, `anodized_titanium` | 碳黑/亮黑同色光泽层次、极细香槟金切边 |
| `bare_metal_ace` | 王牌银翼 · 原铝涂装 | `bare_aluminum` | `gloss_metallic`, `candy_clearcoat` | 航空原铝蒙皮分板色差、防眩光机鼻、闪电带 |

---

## 5. Recommended Super-Resolution Targets (Aspect-Ratio Preserving)

Always match the native texture aspect ratio of each slot (auto-computed by `prep_wt_vehicle.py`'s `_aspect_bake_size()`):
- **Body (`*_body`)**: `4096 × 4096` (65,536 KB DX9 DDS)
- **Turret (`*_turret`)**: `4096 × 4096` (1:1 Western MBTs such as M1A2 SEP/SEP2/SEP3) or `4096 × 2048` (2:1 Soviet/IFV models such as T-80UD / Freccia)
- **Armor Addons (`*_body_add`, `*_turret_add`, `*_trophy`, `*_sep*`, `*_blade`)**: `2048 × 2048` (1:1) or `2048 × 1024` (2:1), pre-baked with per-addon AO & edge maps (`addon_<key>_3d_ao.png`, `addon_<key>_edge.png`)
- **Main Gun (`*_gun`)**: `2048 × 1024` (8,192 KB) or `2048 × 2048` / `1024 × 1024` matching native aspect
- **Roof MG / Accessories (`bag_*`, `ammo_box*`, `water_barrel*`, `mg_*`, `phys_track*`)**: `1024 × 1024` or `1024 × 512`

---

## 6. Modern Multi-Addon MBT Calibration (M1A2 SEP / SEP2 Trophy / SEP3 / OF-40 MTCA)

Empirical analysis of complex top-tier MBT community skins reveals 5 mandatory engineering patterns:

1. **Multi-Addon Armor Coverage (`ground_addon_groups`)**:
   - Modern MBTs carry 5–8 armor texture groups (`*_body_add`, `*_turret_add`, `*_sep`, `*_sep2`, `*_sep3_add`, `*_trophy`, `*_era*`, `*_blade`, RWS mounts). Always parse `template_<unit>/<unit>.blk` via `parse_template_blk()` and inspect `ground_addon_groups` in `vehicle_profile.json` so ERA blocks, APS pods, and dozer blades match the hull & turret seamlessly.
2. **National Tiled Camo Fallback Override (`camo_tile_slots`)**:
   - Small brackets, bolts, and unmapped sub-parts fall back to national tiled camo (`us_camo_olive*`, `it_camo_olive_green*`, `ussr_camo_*`, etc.). Replace these slots with a clean 256×256 theme-colored DX9 tile (`alpha_val=255`) via `generate_ground_accessory_textures(..., camo_tile_slots=...)` so zero stock military green leaks through.
3. **Role-Matched Accessory Coordination (`generate_ground_accessory_textures()`)**:
   - Coordinate external bags/canvas rolls (`bag_*`, `roll_*`: matte fabric `R=rubber`), ammo boxes/barrels/jerrycans/MG mounts (`ammo_box*`, `water_barrel*`, `gas_jerrycan*`, `mg_mount*`: body paint), machine guns (`mg_browning_m2hb`, `mg_m240`: gunmetal), and physical tracks (`phys_track*`: matte dark steel).
4. **Mandatory Alpha Cutout Preservation (`net_*` & `optic_glass*`)**:
   - Wire turret-basket nets (`net_c_c*`, `net_f_c*`, `net_l_c*`), camouflage nets, and optic lenses (`optic_glass*`) store cutout transparency in their Alpha channel (`A[0..255]`). **Never** force `Alpha=0` on these slots. Either skip replacing them or pass their native Alpha array into `write_dx9_dds(..., alpha_mask=orig_alpha)`.
5. **`set_tex` + `replace_tex` + `camo_skin_tex` Dual-Block Compatibility**:
   - Many modern MBT templates bind primary/addon armor via `set_tex{ from:t="..."; to:t="..."; param:t="camo_skin_tex" }` while keeping `_n*` and national `_camo_*` tiles in `replace_tex{}`. Use `write_skin_blk(..., block_type="both", use_camo_param=parsed["uses_camo_param"])` when `parsed["uses_set_tex"]` is `True`.
