# Arachne 0.4.0 / 0.5.0 × `wt-custom-skin` 战争雷霆涂装联合工作流程书

> **适用版本**：Arachne 0.4.0 / 0.5.0（`wt-assets` / `wt-assist` / `wt-protect` / `wt-skin`） + `wt-custom-skin` v1.7.4（AEP 1 插件 `wt-custom-skin.arcplugin` + 双边 CLI 协同）。适用于地面载具、固定翼战机与直升机。

- 载具及精确型号 ID：`________________`　涂装名称：`________________`　修订号：`________`
- 工程原则：**一套涂装只维护一个 `.arcd` 工程**（视觉海报、载具分层、修订历史均保留在同一工程内，不按步骤另存副本）。
- 硬性红线：**严禁修改游戏原始 UV**（不得重新展开、打包、移动、旋转、缩放或拆开重叠 UV 岛）；**严禁导出 DX10 扩展头 DDS**（仅使用经典 128B DX9 `A8R8G8B8` 或模板兼容格式）；**严禁向 `UserSkins/<skin>/` 混入预览图或临时文件**。

---

## 一、端到端联合工作流总览

```mermaid
flowchart TD
    S0["阶段 0 · 环境启动与载具定型\n启动器注入 Python + lookup-unit 解析精确 unit_id / model"]
    S1["阶段 1 · 模型导入与分辨率规划\nArachne wt-assets 导入 LOD 0 .arcd\nsize-plan 计算 原图×2 (长边≤4096)"]
    S2["阶段 2 · 网格整理与原图保护\n保留原始 UV · 自动平滑 30° · 按部件分合集\nwt-protect 保护起落架/行走机构/共享像素"]
    S3["阶段 3 · 风格确立与 4 档 PBR 确认\n同工程视觉海报 + AEP analyze-ref 配色\n确认 4 档漆面 + AEP pbr-preset 写入 edits"]
    S4["阶段 4 · 3D 自动化烘焙与交互精修\nwt-custom-skin 3D 跨岛底漆/对称拉花/多图立绘\nArachne 3D 视口笔刷/图层/轮圈精修与撤销"]
    S5["阶段 5 · 多维质检与棚拍预览\nqc_wt_skin (3D 完整度/接缝ΔE/Mip-3/倒字)\nAEP cycles-render 外部 Cycles GPU 棚拍复核"]
    S6["阶段 6 · 安全膨胀导出与空战武装补丁\n保护区恢复 → 3px 岛外膨胀 → DX9 Mipmap\nwt-skin 导出 + paint_wt_ordnance 3D 导弹/吊舱/尾焰"]
    S7["阶段 7 · 三方 SHA-256 验收与游戏热重载\nAEP verify-skin / CLI audit-delivery 对账\nUserSkins + 工程旁副本 + ZIP → 游戏 Alt+F9 验收"]

    S0 --> S1 --> S2 --> S3 --> S4 --> S5
    S5 -->|"发现错位/接缝/反光问题"| S4
    S5 -->|"质检与预览通过"| S6 --> S7
```

---

## 二、双边能力与入口分工速查

| 工作环节 | 使用工具 | 入口 / 命令 | 核心职责 |
| :--- | :--- | :--- | :--- |
| **桌面启动与环境注入** | 启动脚本 | `Launch-Arachne-With-WTCS.cmd` 或桌面快捷方式 | 清除 `ELECTRON_RUN_AS_NODE`，自动注入 `ARACHNE_PLUGIN_PYTHON` 与 `WT_CUSTOM_SKIN_SCRIPTS` |
| **中英文载具定型** | AEP 1 面板 / CLI | `窗口 → 战雷3D痛涂引擎 → 载具检索` / `wt_unit_lookup.py resolve` | 直读 `lang/char/aces.vromfs.bin`，确定精确 `unit_id`、国家、类型、顶层 `model` 与模板路径 |
| **模型导入与原图保护** | Arachne 内置扩展 | `wt-assets` / `wt-protect` / `wt-assist` | LOD 0 导入 `.arcd`、按合集整理、标记共享 UV 与保护区、轮圈/刻度交互选区 |
| **目标分辨率规划** | 方案二 CLI | `arachne_workflow_bridge.py size-plan` | 按「原图 × 2，长边最高 4096，保持原宽高比」逐张输出目标宽高表 |
| **参考图智能配色** | AEP 1 面板 / CLI | `analyze-ref` / `make_concept_board.py` | 1–6 张参考图 CIELAB 多图锚定、5 色工程色板推导、可选写入底漆填充层 |
| **12 套 PBR × 4 档漆面** | AEP 1 面板 | `窗口 → 战雷3D痛涂引擎 → PBR 漆面` (`pbr-preset`) | 将战雷实测 `_n.R`/`_n.B` 换算为 Arachne `roughness`/`metallic` 并生成可撤销 `edits` |
| **重型 3D 跨岛烘焙** | 方案二 CLI / Agent | `prep_wt_vehicle.py` + `bake_wt_skin.py` + `compose_wt_skin.py` | BVHTree 安全区求解、4 套 3D 程序底漆、多图无拉伸跨岛投射、`mirror_pair` 对称与物理旧化 |
| **空战 3D 导弹与尾焰** | 方案二 CLI / Agent | `paint_wt_ordnance.py` | 解包 `aces.grp` 3D 柱面烘焙导弹/副油箱/吊舱、主题 4 帧加力尾焰并增量合并 `.blk` |
| **外挂真实 PBR 棚拍** | AEP 1 渲染器 | `cycles-render` (`render.external`) / `render_wt_6view.py` | 冻结当前 `.arcd` 修订 `scene.glb`，调用本机 Blender 4.2 Cycles GPU 输出棚拍帧 |
| **亚秒级回贴与 3D 质检** | 方案二 CLI | `wt_uv_lookup.py` + `qc_wt_skin.py` | 像素反查 3D/UV 坐标、0.35s 离线回贴、3D 可见度/圆度/UV 接缝 ΔE/Mip-3/镜像倒字审计 |
| **静态全检与三方对账** | AEP 1 面板 / CLI | `verify-skin` / `arachne_workflow_bridge.py audit-delivery` | 校验目录/单 `.blk`/`.zip` 的 DX9 128B/TGA/Mipmap/注释/路径安全及三方 SHA-256 一致性 |

---

## 三、七阶段实战操作清单（SOP）

### 阶段 0：环境准备与载具定型

- [ ] **启动带桥接环境的桌面端**：双击桌面 `Arachne 阿拉克涅` 快捷方式（或运行 `Launch-Arachne-With-WTCS.cmd`），确认窗口正常打开。
- [ ] **核对启用插件**：进入「设置 → 插件与工具」，确认已启用：
  - `wt-assets`（首次导入必需）
  - `wt-assist`（部件选区/轮圈/色带时必需）
  - `wt-protect`（共图原图保护时必需）
  - `wt-skin`（导出游戏包时必需）
  - **`战雷3D痛涂引擎`（`wt-custom-skin.arcplugin`）**（已完成本机程序信任授权）
- [ ] **精确锁定载具 ID**：在「窗口 → 战雷3D痛涂引擎 → 载具检索」输入中文或英文名（如 `苏-39`、`96B`、`T-80UD`），记录返回的精确 `unit_id`、`model_name` 与国家。
- [ ] **创建并备份官方模板**：在战争雷霆机库进入「外观定制 → 创建涂装样例」，备份 `UserSkins/template_<unit_id>/<unit_id>.blk`，严禁直接在模板目录内覆盖编辑。

### 阶段 1：导入单工程 `.arcd` 与目标分辨率定表

- [ ] **首次创建唯一工程**：在 Arachne 点击「文件 → 导入模型 → 战争雷霆」，按 `unit_id` 搜索型号，选择 **LOD 0** 与 **4K 上限**，等待贴图加载后点击「导入为新工程」。后续所有修订均在同一 `.arcd` 中完成。
- [ ] **整理网格与平滑（不改 UV）**：
  1. 物体模式全选 → 右键「自动平滑渲染」（默认 `30°`）→ 保存工程；
  2. 编辑模式全选顶点 → `M`「按距离合并」（局部 `0.0001 m`），逐面检查 UV 接缝无异常后保存（若薄板/履带误合并立即 `Ctrl+Z`）；
  3. 按部件建立合集（飞机：机身/主翼/垂尾/起落架；陆战：车体/炮塔/主炮/行走机构/附属设备），整理完毕后收起各合集。
- [ ] **逐张确定目标分辨率**：运行 `python arachne_workflow_bridge.py size-plan <贴图目录>`，严格遵守 **原图 × 2、长边最高 4096、保持原宽高比、不做 8K** 原则：
  - `512 × 512 → 1024 × 1024`　｜　`2048 × 2048 → 4096 × 4096`　｜　`4096 × 4096 → 保持`
  - `2048 × 1024 → 4096 × 2048`　｜　`512 × 1024 → 1024 × 2048`　｜　`4096 × 2048 → 保持`

### 阶段 2：材质核对与原图保护

- [ ] **核对通道约定**（`_n` 按非颜色数据读取，避免重复转换）：
  - `_c`：RGB 底色 + Alpha（陆战自定义主装甲 `Alpha=0`，镂空网/镜片保留原 Alpha；空战 `Alpha=255`）
  - `_n`：`R` = 光滑度（`roughness = 1 - R/255`），`B` = 金属度（`metallic = B/255`），`G / Alpha` = 法线 `Y / X`
- [ ] **执行共图原图保护**：
  - **飞机**：起落架独立贴图不替换；与机身共图时在 `wt-protect` 选中起落架合集，核对浅色保护区与橙色共享像素后「应用保护」。
  - **陆战**：对车体同步勾选行走机构、附属设备等共图合集，确认橙色共享像素默认保留原图。
- [ ] **（可选）排查重叠面**：在视口叠加层开启「高亮重叠面」（红=共面，黄=近共面 `≤0.1 mm`）；仅按需开启「抑制重叠闪烁」，未经确认不删面、不移几何。

### 阶段 3：视觉海报先行与 4 档 PBR 漆面确认

- [ ] **参考图智能配色**：通过 AEP 面板 `analyze-ref` 上传主参考图（或多图运行 `make_concept_board.py --palette-anchor auto` 自动防 CIELAB 多图色差紊乱），获取 5 色工程色板与 Top-3 风格/PBR 方案。
- [ ] **同工程制作纯视觉海报**：在当前 `.arcd` 工程的图像编辑器内新建独立文档「视觉海报」（不放载具/剪影/UV 框），仅以角色、配色、字体、图形与留白确定风格并向用户确认；确认前不开始车身/机身排版。
- [ ] **显式确认 4 档漆面状态**：铺完底漆后、排版前，明确选定以下四档之一并记录需保持原样的部件：
  1. `brand_new`（纯新：清除污渍划痕，平坦法线覆盖铆钉焊缝）
  2. `fresh_paint`（新漆：清除污渍划痕，保留铆钉与板缝结构纹理）
  3. `light_wear`（轻微使用感：略哑，保留适度使用纹理）
  4. `native_weathered`（保留原版做旧：高哑光实战质感）
- [ ] **一键应用 PBR 漆面参数**：打开「窗口 → 战雷3D痛涂引擎 → PBR 漆面」，选定材质槽、12 套战雷实测预设（如空战痛机 `air_itasha_silk`、陆战冰瓷 `gloss_porcelain`、原铝 `bare_aluminum`）、漆面档位与区域曲线（`base`/`art`/`trim`/`metal`/`rubber`），先点 **「预览变化」** 核对数值，再点 **「应用（支持撤销）」**。

### 阶段 4：自动化 3D 粗烘与 Arachne 交互精修

- [ ] **多张立绘统一调色**：以已确认的视觉海报为基准，逐张统一各处立绘的肤色、暗部色相、明度与饱和度。
- [ ] **路径 A（复杂跨岛/多图/程序底漆 → `wt-custom-skin` 3D 自动化先行）**：
  - 使用 `prep_wt_vehicle.py` + `bake_wt_skin.py`（基于 `safe_rect`/`safe_circle`、`mirror_pair`、4 套 3D 无缝底漆与 SHA-256 增量缓存）一次性完成零拉伸跨岛烘焙；
  - 将生成的分层贴图导入 Arachne 对应纹理集作为基础图层，进入精修。
- [ ] **路径 B（局部精修/文字/轮圈/色带 → Arachne 视口交互完成）**：
  - 在 3D 视口投射定位、在图像编辑器精修边缘、在 UV 编辑器对照接缝；文字与标识保持独立可编辑层，避开镜像与共享 UV 区域；
  - 使用 `wt-assist` 制作轮圈、环形刻度与轴向色带（共享 UV 默认跳过，仅在对称部件选齐且无异向重叠时勾选「允许一致复用」）。

### 阶段 5：多维质检与 Cycles 棚拍复核

- [ ] **亚秒级像素定位与回贴**（可选快速迭代）：通过 `wt_uv_lookup.py pick` 从四视图直接反查 3D `center`/`proj_dir`，或用 `wt_uv_lookup.py proof --auto-dir` 0.35 秒检查贴图方向与反字。
- [ ] **3D 完整性与三层表面质检**：运行 `qc_wt_skin.py` 检查所有贴花的 3D 可见完整度、圆形 36 扇区圆度、UV 接缝 CIELAB ΔE、Mip-3 远距可读性与镜像倒字风险；有 `fail` 项按 `suggested_spec_patch` 修正后复验。
- [ ] **Cycles GPU 真实 PBR 棚拍**：在 Arachne 外部渲染器选择 **`Blender Cycles 棚拍渲染`（`cycles-render`）**（或运行 `render_wt_6view.py`），在多角度光照下核查金属反光、粗糙度过渡与旧图案是否透出。
- [ ] **保存工程**：日常直接「保存工程」；同步本地备份时覆盖同名 `.arcd` 文件，不按步骤或修订号制造多份工程副本。

### 阶段 6：安全膨胀导出与空战 3D 武装补丁

- [ ] **核对导出预设与保护清单**：打开工程根目录同名 `.delivery.json` 核对待替换贴图与保护合集，确认本轮新绘的轮组/附件未被旧保护规则误覆盖。
- [ ] **严格按四步顺序导出贴图**（`wt-skin` 与 `wt_skin_toolkit.py` 规范一致）：
  1. 合成目标分辨率（原图 × 2，长边 `≤4096`）；
  2. 恢复原生保护区（`_c` / Alpha / `_n`）；
  3. **执行 3px 岛外 UV 边缘膨胀**（勾选 `wt-skin` 的「UV 边缘膨胀 3 px」，或调用 `write_dx9_dds(..., dilate_px=3)`，仅填充岛外空白，不侵占保护区与邻岛）；
  4. 生成完整 DX9 Mipmap 链（`A8R8G8B8` 128B 经典头，不额外翻转法线 Y）。
- [ ] **（空战选配）生成 3D 导弹 / 吊舱 / 尾焰补丁**：运行 `paint_wt_ordnance.py` 从 `aces.grp` 3D 柱面烘焙配套导弹/副油箱/吊舱并保留导引头光学玻璃，确认展示板后以 `--deploy` 增量合并至 `<unit_id>.blk`。
- [ ] **（可选）同族衍生型号多 `.blk` 适配**：使用 `compose_wt_skin.py --family-blks` 仅对 UV 拓扑兼容的同族型号生成独立 `.blk` 与补缺贴图，共用贴图只存一份。

### 阶段 7：三方 SHA-256 验收与游戏内实机检查

- [ ] **三方一致留档**：每次交付均同步维护三处成品：
  1. 游戏安装目录：`War Thunder\UserSkins\<涂装名>\`（仅放 `.blk` 与 `.dds`/`.tga`）
  2. 工程旁归档副本：`<工程目录>\<涂装名>\`
  3. 发布压缩包：`<涂装名>.zip`
- [ ] **执行三方静态全检与 SHA-256 对账**：在 AEP 面板运行 `verify-skin` 或在终端运行：
  ```powershell
  python arachne_workflow_bridge.py audit-delivery --userskins-dir <游戏目录> --archive-dir <归档副本> --zip-path <发布ZIP> --unit-id <unit_id>
  ```
  确认 `triple_parity_ok: true`、`errors: []`。
- [ ] **游戏内最终验收**：
  1. 进机库点击「更新自定义涂装列表」并按 **`Alt + F9`** 热重载；
  2. 拉近、拉远并斜看 UV 接缝，确认无黑边、无串色、无远距闪烁；
  3. 试飞/试驾切换光照检查文字方向、立绘面部亮度（`B=0` 无灰脸）、起落架/保护区与损伤状态。

---

## 四、常见问题与排错速查

| 现象 | 优先排查项 | 处理方式 |
| :--- | :--- | :--- |
| 双击桌面快捷方式闪退 | `.cmd` 含中文路径却用 UTF-8 无 BOM 保存，或 `ELECTRON_RUN_AS_NODE=1` 残留 | 改用 GBK（CP936）+ CRLF 保存 `.cmd` 并清除 `ELECTRON_RUN_AS_NODE`，或使用 `Launch-Arachne-With-WTCS.cmd` |
| AEP 1 插件报找不到模块 / Python | 启动 Arachne 前未注入 `ARACHNE_PLUGIN_PYTHON` 或 `WT_CUSTOM_SKIN_SCRIPTS` | 通过 `Launch-Arachne-With-WTCS.cmd` 启动，指向含 `numpy`/`cv2`/`PIL` 的 Blender Python |
| `arachne plugin install` 提示需启动工作台 | 离线状态下 CLI 无法直接暂存 AEP 包 | 先启动桌面端（或 `arachne plugin serve`），或直接在「设置 → 插件与工具」点 **`安装 AEP`** |
| 应用 PBR 预设报修订冲突 | 提交前工程已发生新修改，导致 `revision` 过期 | 在面板重新点击「预览变化」刷新修订号后再点「应用」 |
| 游戏内拉远出现 UV 接缝黑边 | 导出未开启 3px 岛外膨胀或缺少完整 Mipmap 链 | 按顺序复核：`保护区恢复 → 3px 膨胀 → 完整 DX9 Mipmap` |
| 游戏内立绘发灰或整机像镜面 | `_n` 金属度 `B` 过高（立绘区未归零）或光滑度 `R` 误反转 | 用 `pbr-preset` 切换 `zone=art`（`B≈0`）并确认导出选项为「战雷原图」不额外翻转 |
| 游戏列表看不到涂装或部分未生效 | `.blk` 文件名与准确 `unit_id` 不符、大小写错位或含 DX10 DDS | 运行 AEP 面板 `verify-skin` 定位缺失/错位文件与非法文件头 |
