# War Thunder Ground Vehicle DDS Binary & Multi-Zone PBR Specification

## 1. Mandatory DX9 Binary Format (In-Game Verified)

1. **No `DX10` Extended Header**: War Thunder ground `UserSkins` silently rejects `BC7_UNORM` (`fourcc=DX10`). Always output **128-byte classic DX9 uncompressed `A8R8G8B8` DDS**:
   - `dwSize=124`, `dwFlags=0x2100F`, `pf_flags=0x41` (`DDPF_RGB | DDPF_ALPHAPIXELS`), `fourcc=0`, `dwRGBBitCount=32`, masks `(0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)`, `mips=1`.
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

## 3. Built-In 12 Declarative PBR Surface Presets (`wt_skin_toolkit.PBR_PRESETS`)

Each preset defines `(R=Smoothness, B=Metallic)` for 8 physical zones plus `ao_base`, `ao_art`, `gamma`, and `edge_strength`.

| Preset ID | 中文名称 | 分类 | `base` | `accent` | `art` | `metal` | `hub` | `rubber` | `ao_base` / `edge` |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `gloss_porcelain` | 冰瓷钢琴清漆 | 高光清漆 | `222 / 56` | `212 / 118` | `224 / 42` | `238 / 235` | `214 / 148` | `46 / 4` | `0.40 / 0.17` |
| `gloss_metallic` | 豪华珠光金属 | 高光清漆 | `208 / 96` | `212 / 112` | `224 / 38` | `232 / 228` | `210 / 142` | `56 / 6` | `0.44 / 0.18` |
| `candy_clearcoat` | 糖果电镀清漆 | 高光清漆 | `236 / 148` | `238 / 168` | `230 / 44` | `244 / 240` | `226 / 186` | `44 / 4` | `0.36 / 0.19` |
| `ceramic_pastel` | 奶油釉面微光 | 高光清漆 | `188 / 18` | `192 / 28` | `204 / 16` | `220 / 212` | `196 / 108` | `48 / 4` | `0.34 / 0.11` |
| `air_itasha_silk` | 航空丝缎痛机漆 | 空战专用 | `174 / 34` | `182 / 62` | `188 / 20` | `230 / 232` | `192 / 168` | `42 / 4` | `0.38 / 0.10` |
| `air_stealth_ram` | 五代机吸波隐身 | 空战专用 | `114 / 32` | `132 / 48` | `148 / 22` | `216 / 226` | `144 / 96` | `38 / 3` | `0.46 / 0.12` |
| `anodized_titanium` | 阳极氧化钛金 | 金属机能 | `176 / 214` | `186 / 224` | `194 / 34` | `226 / 240` | `192 / 218` | `42 / 4` | `0.52 / 0.21` |
| `bare_aluminum` | 拉丝原铝蒙皮 | 金属机能 | `196 / 226` | `184 / 96` | `198 / 32` | `234 / 242` | `204 / 222` | `42 / 4` | `0.48 / 0.16` |
| `tactical_satin` | 机能半哑烤漆 | 金属机能 | `146 / 48` | `152 / 56` | `182 / 24` | `178 / 192` | `156 / 92` | `48 / 4` | `0.58 / 0.14` |
| `carbon_stealth` | 碳纤暗夜隐身 | 暗夜隐身 | `126 / 62` | `198 / 184` | `192 / 28` | `228 / 226` | `168 / 152` | `40 / 3` | `0.54 / 0.16` |
| `weathered_matte` | 写实军用哑光 | 写实战场 | `92 / 22` | `96 / 26` | `118 / 14` | `168 / 198` | `110 / 68` | `38 / 2` | `0.66 / 0.20` |
| `desert_dusty` | 沙尘战损重旧化 | 写实战场 | `64 / 12` | `72 / 16` | `94 / 10` | `148 / 176` | `86 / 48` | `32 / 2` | `0.72 / 0.24` |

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
