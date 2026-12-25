# `wt-custom-skin` 使用手册（用户指南）

`wt-custom-skin` 是一套面向 **战争雷霆（War Thunder）** 的 3D 高精度自定义涂装（`UserSkins`）制作插件，支持 **陆战载具（坦克 / 步战车 / 轮式战车）** 与 **空战载具（飞机 / 直升机）**。

插件支持 **多图指定部位与主色调锚定防色差紊乱**、**先看 3D 六视角预览再确认部署** 与 **8 套涂装构图流派 × 12 套 PBR 漆面材质自由混搭（含 2 套空战专属校准材质，共 96 种组合）**，通过直接解包原版 LOD 0 3D 模型并在 Blender GPU 中逐像素烘焙 4K 贴图、3D AO、定制轮毂 / 空战 6 区蒙皮与多区 PBR 法线（`_n.dds`），无需手工在 2D UV 展开图上盲贴对齐，也不需要安装 War Thunder CDK。

---

## 零、30 秒上手速查（三步出图 + 三句万能指令）

| 步骤 | 你只需要做什么 | 你会看到什么 |
| :--- | :--- | :--- |
| **第 1 步 · 发图说载具** | 发送 **1–6 张参考图**并说明载具名；可自由指定每张图贴哪里（如**车尾引擎盖**、车体两侧、机背主翼、垂尾）；多图色调不同时可指定「按图 1 定整车底色」 | AI 自动核对部位映射与多图色差（自动锚定主图防紊乱），给出整车配色与 Top-3 方案确认 |
| **第 2 步 · 看 3D 预览微调** | 查看生成的 **3D 六视角实机效果图**（此时**不会写入游戏目录**），不满意直接说哪里要改 | 可无限次指令精修（加引擎盖特写、放大缩小、换图、改亮度/漆面），改完重新出预览 |
| **第 3 步 · 确认写入游戏** | 回复 **「确认部署」** | 仅将纯净 DX9 `.dds` 与 `.blk` 写入 `UserSkins`，游戏车库按 **`Alt + F9`** 立即生效 |

### 3 句万能对话模板（直接复制改载具名即可）
1. **单图省心版**：`用这张图给【载具名】做自定义涂装，先出配色方案和 3D 六视角预览，暂不写入游戏目录。`
2. **多图指定部位 + 主色调防紊乱版**：`用这 3 张图给【载具名】做涂装：按图 1 定整车底色，图 1 贴车体左侧，图 2 贴车尾引擎盖（局内第三人称常看），图 3 贴车体右侧，先出预览图。`
3. **预览后局部修改版**：`把车尾引擎盖的人物脸部再放大居中一点，整车漆面从哑光换成高光冰瓷清漆，重新渲染预览；没问题就部署到游戏。`

---

## 一、安装与环境准备

### 1. 前置工具（需自行安装，本插件不含第三方二进制）

| 工具 | 作用 | 最低要求 / 说明 |
| :--- | :--- | :--- |
| **War Thunder** | 游戏客户端与 `UserSkins` 部署目标 | Steam 版或官网独立版均可 |
| **Blender 4.2 LTS+** | 3D 诊断、Cycles GPU 烘焙与 6 视角质检渲染 | 官方下载：[blender.org/download/lts/4-2](https://www.blender.org/download/lts/4-2/) |
| **`wt-unpack`** | 将游戏 `.grp` / `.dxp.bin` 直接导出为 glTF 2.0 + 原生 PNG | 建议放至工作区 `tools/` 目录或加入系统 `PATH` |
| **Python 依赖** | 图像处理与 DX9 DDS 写出 | 需在 Blender 内置 Python 安装 `Pillow`、`numpy`、`opencv-python` |
| **`dsh-blender` MCP**（可选） | GPU 后台作业队列与桌面 Blender 实时连接 | 未安装时仍可直接通过 Blender 命令行离线运行 |

### 2. 安装插件到 Antigravity

- **Windows（一键安装）**：
  ```powershell
  git clone https://github.com/Yuzu-offici/wt-custom-skin.git
  cd wt-custom-skin
  .\install.ps1
  ```
- **macOS / Linux（手动复制）**：
  将整个仓库复制到 `~/.gemini/config/plugins/wt-custom-skin/`。

### 3. 运行环境体检与设置默认风格

```powershell
python "$env:USERPROFILE\.gemini\config\plugins\wt-custom-skin\skills\wt-custom-skin\scripts\wt_env.py" --doctor
```

- 正常情况输出 `verdict=pass`，并自动列出探测到的 `game_dir`、`userskins_dir`、`blender_exe`、`blender_python` 与 `wt_unpack_exe`。
- 可将仓库根目录的 `config.example.json` 复制为插件目录内的 `config.json`（或 `~/.gemini/config/wt-custom-skin.json`），手动覆盖路径或设置常用默认风格：
  ```json
  {
    "game_dir": "E:\\SteamLibrary\\steamapps\\common\\War Thunder",
    "work_dir": "D:\\WT_Skin_Workspace",
    "blender_exe": "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe",
    "wt_unpack_exe": "D:\\WT_Skin_Workspace\\tools\\wt-unpack.exe",
    "default_livery_style": "itasha_clean",
    "default_pbr_preset": "gloss_porcelain",
    "default_vehicle_type": "ground"
  }
  ```

---

## 二、两种选风方式：以图定调 & 8×12 自由菜单

### 方式 A：以图定调与多图主色调锚定（推荐 · 支持 1–6 张参考图）

无需懂得配色参数或 PBR 术语，直接在对话中发送 1 张或多张图片（可自由指定每张图贴哪个部位，如车尾引擎盖、左右车体、炮塔顶、机背主翼、双垂尾），插件内置引擎 `analyze_ref_style.py` 会自动完成：
1. **多图色差检测与主色调锚定防紊乱**：当传入 2 张及以上色调差异明显的参考图（如暖粉图 + 深蓝夜空图）时，引擎在 CIELAB 空间自动检测色差冲突（$\Delta E$ / 明度 / 冷暖冲突），默认锁定 **图 1（或你指定的 `--palette-anchor` 主图）** 作为整车工程配色基准，其余异色图自动归为局部贴图并做边缘氛围融色，不会出现配色混乱或发灰。
2. **5 角色工程配色分配（智能避开肤色主甲）**：自动将主图色系分配为 **主装甲基底（48%）/ 几何分色辅色（22%）/ 深色骨架压重（16%）/ 高光切线拉花（9%）/ 金属镀层标识（5%）**，并同步生成 **4 层轮组配色（哑光黑胶胎 / 锻造轮盘 / 撞色外唇 / 金属轴盖）**。
3. **Top-3 风格与材质推演 + 先预览后部署**：自动推荐 A/B/C 三套方案并输出带部位标签的 `1920×1080` 概念展板与 `*_blueprint.json`；完成 3D 烘焙后先生成 **六视角效果图预览** 供你核查与微调，确认满意后再将纯净 `.dds` 与 `.blk` 写入 `UserSkins` 目录（不会把效果图混进游戏文件夹）。

> 进阶可选：如果希望用可视化界面拖放分配多图部位或离线试看材质球，可自行在浏览器打开 [`handbook.html`](../skills/wt-custom-skin/resources/handbook.html)（日常直接发对话即可，无需强制打开）。

### 方式 B：菜单点选与自由混搭（8 流派 × 12 材质 = 96 种组合）

制作前可任选一套 **涂装构图流派（决定整车图案、几何线与布局）**，并沿用其推荐材质或自由混搭任意一套 **PBR 漆面材质（决定反光抛光度、金属度与旧化强度）**。

### 1. 可选 8 套涂装构图流派（`--style`）

| 流派 ID | 中文名称 | 分类 | 默认推荐 PBR | 核心视觉特征与适用场景 |
| :--- | :--- | :---: | :---: | :--- |
| `itasha_clean` | 清透痛车 · 四面精裁 | 二次元痛车 | `gloss_porcelain` | 四面角色等比精裁、柔和羽化、大面积留白清漆、干净标语 |
| `astral_elegance` | 星轨礼服 · 典雅几何 | 二次元痛车 | `gloss_metallic` | 炮塔星盘同心金环、对称斜切双色几何、2px 香槟金镶边 |
| `cyber_mecha` | 赛博机甲 · 工业铭文 | 机能科幻 | `anodized_titanium` | 硬边多边形装甲分缝、警示斜纹、科技编号与冷银倒角 |
| `racing_livery` | 赛车拉花 · 竞速条纹 | 竞速潮流 | `candy_clearcoat` | 车头贯通双赛车条纹、车号铭牌、高对比撞色轮毂外唇环 |
| `splinter_camo` | 现代几何 · 碎裂迷彩 | 现代战术 | `tactical_satin` | 4K 逐像素无锯齿折线碎裂迷彩（M90 / 苏-57 风）、低可视编号 |
| `historical_realistic` | 历史写实 · 原厂战损 | 写实军事 | `weathered_matte` | 考证军用色底漆、识别白带/标号、棱边露钢与真实 3D AO |
| `stealth_blackgold` | 暗夜黑武士 · 极简黑金 | 极简奢华 | `carbon_stealth` | 曜石碳黑与亮黑同色光泽分层、极细镜面香槟金/赤红切边 |
| `bare_metal_ace` | 王牌银翼 · 原铝涂装 | 空战经典 | `bare_aluminum` | 航空原铝蒙皮分板色差、防眩光哑黑机鼻、高可视闪电识别带 |

### 2. 可选 12 套 PBR 漆面材质预设（`--pbr-preset`，含 2 套空战专属校准预设）

| 材质 ID | 中文名称 | 分类 | 主甲 `R/B` | 金属件 `R/B` | 橡胶胎 `R/B` | 质感定位与适用主题 |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `gloss_porcelain` | 冰瓷钢琴清漆 | 高光清漆 | `222 / 56` | `238 / 235` | `46 / 4` | 清透镜面钢琴漆，适合白蓝、冰雪、高明度清透痛车 |
| `gloss_metallic` | 豪华珠光金属 | 高光清漆 | `208 / 96` | `232 / 228` | `56 / 6` | 跑车级金属珠光过渡配香槟金镀层，适合深蓝、星空、礼服风 |
| `candy_clearcoat` | 糖果电镀清漆 | 高光清漆 | `236 / 148` | `244 / 240` | `44 / 4` | 镜面超跑糖果清漆配高金属底，适合樱红、赛车拉花、高饱和痛车 |
| `ceramic_pastel` | 奶油釉面微光 | 高光清漆 | `188 / 18` | `220 / 212` | `48 / 4` | 温润瓷釉低金属配极浅 AO，不脏肤色，适合粉彩/水彩/治愈痛车 |
| `air_itasha_silk` | 航空丝缎痛机漆 | 空战专用 | `174 / 34` | `230 / 232` | `42 / 4` | 高空强光校准丝缎漆，立绘不过曝泛白，配哑光雷达罩与高金属尾喷口 |
| `air_stealth_ram` | 五代机吸波隐身 | 空战专用 | `114 / 32` | `216 / 226` | `38 / 3` | 参照 F-35 实机吸波涂层校准，适合现代五代机与低可视数码迷彩 |
| `anodized_titanium` | 阳极氧化钛金 | 金属机能 | `176 / 214` | `226 / 240` | `42 / 4` | 丝缎高金属钛合金表面配锐利冷色棱边，适合赛博机甲与科幻风 |
| `bare_aluminum` | 拉丝原铝蒙皮 | 金属机能 | `196 / 226` | `234 / 242` | `42 / 4` | 自然航空裸金属反射，专为冷战喷气机、二战银翼战机打造 |
| `tactical_satin` | 机能半哑烤漆 | 金属机能 | `146 / 48` | `178 / 192` | `48 / 4` | 细腻工业半哑光烤漆，无油污脏斑，适合碎裂迷彩与罗德岛工业风 |
| `carbon_stealth` | 碳纤暗夜隐身 | 暗夜隐身 | `126 / 62` | `228 / 226` | `40 / 3` | 深邃微缎碳黑配镜面金银细边反差，适合暗夜黑武士与隐身涂装 |
| `weathered_matte` | 写实军用哑光 | 写实战场 | `92 / 22` | `168 / 198` | `38 / 2` | 低反光军用哑光配 0.20 棱边露钢，还原写实历史部队质感 |
| `desert_dusty` | 沙尘战损重旧化 | 写实战场 | `64 / 12` | `148 / 176` | `32 / 2` | 极低反光粗颗粒哑光配强 3D AO 与暖砂砾磨损，适合沙漠/重战损 |

---

## 三、日常使用方式（在对话中直接点选风格开工）

启用插件后，在任意 Antigravity 对话中用自然语言点名目标载具与风格即可自动执行：

### 场景 1：发图自动定调，先看整车配色与 Top-3 方案展板（最常用）
> “基于我发的这张图（或这两张图）给 T-80UD（或意大利 25mm 箭）做整车风格与配色设计，先按图片自动推演方案并生成 1920×1080 概念展板给我选。”

- **你会收到**：`1920×1080` 概念展板 + `*_blueprint.json`（含图像视觉 DNA、智能避开肤色的 5 角色工程色板、4 层轮组配色、Top-3 推荐方案 A/B/C 与水印核实项）。回复选 A / B / C 或指定想改的流派/材质即可开工。

### 场景 2：跨风格自由混搭（示例）
- **二次元 + 机能科幻**：`cyber_mecha` × `gloss_porcelain`（机甲分缝铭文 + 高抛光白蓝清漆）
- **水彩痛车 + 温润质感**：`itasha_clean` × `ceramic_pastel`（极浅阴影不脏肤色 + 奶油瓷釉微光）
- **黑金低奢痛车**：`stealth_blackgold` × `gloss_metallic`（暗夜曜石黑珠光 + 镜面香槟金细线）
- **战机银翼涂装**：`bare_metal_ace` × `bare_aluminum`（拉丝原铝机身 + 翼尖高可视识别带）

### 场景 3：端到端高精度 3D 制作并部署
> “确认采用该组合，利用 Blender GPU 制作并提高精度，直接部署到游戏 `UserSkins` 目录，做完给我六视角渲染预览。”

### 场景 4：无损一键切换已有涂装的漆面材质
> “保留当前构图不变，把整车漆面从 `tactical_satin` 切换为 `candy_clearcoat`（或 `carbon_stealth`），重新合成 `_n.dds` 并刷新。”

### 场景 5：现代复杂主战坦克（多附加装甲 / UV 防串图 / 安全区零缺口）与轮组精修
> “给 M1A2 SEP2 Trophy（或 T-80UD / M1A2 SEP3 / OF-40 MTCA）做全套涂装，车尾引擎盖贴角色图、炮塔顶面加完整圆形徽记，附加装甲与配件同步上色，保持网兜镂空不穿帮。”

- **v1.6 声明式引擎、自动完整度质检与陆战防错增强**：
  - **多部件 UV 冲突检测（`body_uv_conflict.png` / `turret_uv_conflict.png`）**：预处理阶段自动扫描所有三角面在 UV 空间的实际重叠，把左右镜像和同侧复用小件（散热百叶窗、挡泥板、复用挂钩/反应装甲）标记并自动隔离，根治局部贴图撕裂与串图；
  - **安全平坦区与最大内切圆测算（`safe_zones`）**：通过 3D 射线遮挡检测自动算出引擎盖（`engine_deck`）、炮塔顶（`turret_top`）、首上（`ufp`）与侧裙的最大无遮挡矩形和最大内切圆，配合声明式 `skin_spec.json` + `bake_wt_skin.py` + `compose_wt_skin.py`，大幅降低多轮微调难度（对 DeepSeek 等通用模型同样稳定），圆形徽记严丝合缝无缺口；
  - **自动 3D 量化完整度质检（`qc_wt_skin.py` → `qc_report.json`）+ 正交米制标尺特写（`--closeup --ruler`）**：合成后自动对每个贴花执行 3D 射线可见性与 36 扇区圆度缺口检测，精准指出被哪个部件遮挡/往哪边出现缺口，并给出直接可写入 `skin_spec.json` 的 `offset/scale` 纠偏建议；可选输出带 0.25m/0.5m 米制标尺与安全区框线的正交局部特写图；
  - **现代陆战全套配套**：自动解析 `replace_tex` / `set_tex`（含 `camo_skin_tex`），支持 1:1 4K 炮塔、多附加装甲、`net_*`/`optic_glass*` 镂空保护、布包/油桶/机枪/履带按角色配色与国家底纹迷彩兜底，以及 3D 径向轮轴黑胶胎精修。

### 场景 6：制作空战飞机 / 直升机涂装与 3D 配套导弹/挂载定制（v1.7 全面升级）
> “用空战模式帮我做一个 F/A-18D（或幻影 2000-5Ei / F-15J(M) / Su-30SM2）的自定义涂装，并同步用 `paint_wt_ordnance.py` 定制配套导弹与副油箱，弹身印角色名与主题色环，先出多弹并排预览展板给我看。”

- **空战专项增强**：自动解析游戏车库生成的 `template_<unit>/<unit>.blk`（精准区分现代战机 `*_c*` 与早期飞机 `*_a*`）；自动剔除透明座舱盖，保护起落架舱与尾喷口原生金属细节，叠加 4K 纯法线航空蒙皮缝线与铆钉（杜绝原版机徽文字残影），自动清除 `aircraft_normal_detail_n*` / `aircraft_metal_detail_c*` 全局金属划痕噪点。
- **3D 配套导弹 / 副油箱 / 吊舱 / 炸弹引擎（v1.7）**：从 `aces.vromfs.bin` 自动发现该机可挂全部导弹与外挂，从 `aces.grp` 解包原版 LOD 0 3D 模型与高清法线，自动识别真实的独立 `_c` / `_n` 槽位名（解决 AIM-120B / MICA-EM 等跨名复用坑）；基于 3D 圆柱坐标与径向弹翼分离逐像素烘焙 4 套风格（`itasha_theme` / `racing_astral` / `tactical_stencil` / `stealth_mecha`），支持双面正向自定义文字铭文、环绕小图贴花、红外导引头玻璃保护与原版铆钉保留；支持先出多弹并排渲染展板确认，再安全增量合并进已有战机 `UserSkins/<skin>/<unit>.blk`（无需重做飞机）。

---

## 四、游戏内加载与实机热重载

1. 打开战争雷霆车库，选中对应载具进入 **外观自定义**。
2. 在右侧 **自定义涂装** 下拉菜单中选择新生成的文件夹名（例如 `it_freccia_broken_dreams`）。
3. 后续在对话中切换漆面预设、微调配色或立绘位置后，**无需重启游戏**，切回游戏窗口直接按 **`Alt + F9`**（或点击刷新图标）即可立即看到最新实机效果。
4. 如需在电脑上 360° 自由缩放检查模型细节，可直接用 Blender 打开工作区 `models/<unit_id>/` 下生成的最终 `.blend` 工程文件。

---

## 五、进阶命令行工具速查（脱离对话单独调用）

全部脚本位于插件目录 `skills/wt-custom-skin/scripts/`：

```powershell
# 1. 环境健康检查（输出 JSON 可追加 --json）
python .\wt_env.py --doctor

# 2. 以玩家参考图自动分析视觉 DNA、派生 5 角色整车配色与 Top-3 方案蓝图
python .\analyze_ref_style.py --ref reference.jpg --out-json design_blueprint.json

# 3. 查看全部 8 套涂装流派与 12 套 PBR 材质预设（可追加 --json）
python .\wt_skin_toolkit.py --list-styles

# 4. 单命令拆包 LOD 0 + 材质槽分组 + UV 重叠检测 + 轮轴测算 + 4K AO 烘焙
python .\prep_wt_vehicle.py --unit it_freccia --model freccia --vehicle-type ground

# 5. 生成 1920x1080 概念展板（默认 --style auto 以图定调，支持传入多张参考图或手动覆写流派/材质）
python .\make_concept_board.py --ref front.jpg side.jpg --style auto --pbr-preset auto --vehicle-img raw_4view.png --out concept_board.png

# 6. 包围盒自适应六视角 GPU 渲染验收（--gloss 开启清漆/哑光橡胶对比材质）
blender -b --python .\render_wt_6view.py -- `
  --profile vehicle_profile.json --final-dir final_png --out-dir renders_6view --out-blend preview.blend --gloss
```

交互式风格混搭器与双光源 PBR 材质模拟器可直接用浏览器打开 [`../skills/wt-custom-skin/resources/handbook.html`](../skills/wt-custom-skin/resources/handbook.html)。

---

## 六、常见问题排查（FAQ）

| 现象 | 常见原因 | 解决方法 |
| :--- | :--- | :--- |
| 游戏内选择涂装后完全不显示，仍为原版绿色 | 导出了 `DX10` 扩展头 DDS（如 `BC7_UNORM`），或陆战 `_c.dds` 的 `Alpha=255` | 必须使用插件内置 `write_dx9_dds(..., vehicle_type="ground")` 导出 128 字节 DX9 `A8R8G8B8` 且 `Alpha=0` |
| 阳光下车体发脏、出现大片灰黑油斑划痕 | 只替换了 `_c.dds`，未同步替换 `_n.dds` | 用 `build_normal_dds_from_preset()` 重构 `_n.dds` 并写入 `.blk` |
| 车轮毂上莫名印出车尾文字，或左右两侧出现反字 | 战雷存在镜像共享 UV 或轮毂共享 UV 未隔离 | 确认合成阶段调用了 `isolate_projection_masks()` 减去膨胀后的 `lfull/rfull` 与轮组遮罩 |
| 轮胎顶部锯齿块泛白，或轮胎反光像塑料 | 用平面 `Z` 阈值漏切胎顶，且橡胶区未屏蔽金属倒角 | 使用 `prep_wt_vehicle.py` 测算的精确轮轴坐标做 3D 径向包覆，并设橡胶区低光滑低金属 |
| 装甲斜线、碎裂迷彩或炮管色带出现锯齿阶梯 | 使用了顶点色（Vertex Color）分色 | 改用 `ShaderNodeNewGeometry.Position` 逐像素 Cycles 烘焙 |
| 桌面 Blender 连接 `dsh-blender` 时突然断开 | 在 GUI 会话内误调了 `bpy.ops.wm.read_factory_settings()` | 重耗时导入与 4K 烘焙交由 headless 作业执行，桌面 GUI 仅用 `File → Open` 打开最终 `.blend` |
| Windows 报错 `PermissionError` 或 PowerShell 引号错误 | 调用了只读系统 Python 或在 PS 5.1 使用复杂嵌套 `-c` | 使用 `wt_env.py` 解析出的 `blender_python` 并通过 `.py` 脚本文件运行 |
