# Arachne 0.4.0 集成（AEP 1 插件 + 双边 CLI 协同）

本目录提供 `wt-custom-skin` 零侵入嵌入 **Arachne 0.4.0** 的两种协同方式（保留主仓库 Apache-2.0 协议，无需修改 Arachne 主源码）：

## 方式一：AEP 1 原生插件（`wt-custom-skin.arcplugin`）

### 1. 打包与校验
```powershell
arachne plugin pack .\pkg --output wt-custom-skin.arcplugin
arachne plugin validate wt-custom-skin.arcplugin
```

### 2. 带 Python 环境启动 Arachne 桌面端
使用同目录下的启动脚本自动注入 `ARACHNE_PLUGIN_PYTHON`（优先复用 Blender 内置 Python）与 `WT_CUSTOM_SKIN_SCRIPTS`，并自动清理 `ELECTRON_RUN_AS_NODE`：
```powershell
.\Launch-Arachne-With-WTCS.ps1
```

### 3. 在工作台安装并启用
1. 在运行中的 Arachne 桌面端打开「**设置 → 插件与工具**」，选择本地文件 `wt-custom-skin.arcplugin`（或在工作台运行时执行 `arachne plugin install wt-custom-skin.arcplugin` 暂存）；
2. 核对来源与权限，点击**确认安装并信任本机程序**；
3. 启用后可在「窗口 → 战雷3D痛涂引擎」、材质槽工具栏与外部渲染器中使用全部 6 项能力：
   - `lookup-unit`：中英文载具检索（直读客户端 `vromfs`）
   - `pbr-preset`：12 套实测战雷 PBR 预设 × 4 档漆面一键预览/写入（支持 `Ctrl+Z` 撤销）
   - `analyze-ref`：参考图 CIELAB 智能配色与可选底漆写入
   - `verify-skin`：目录 / `.blk` / `.zip` 静态全检 + 双副本 SHA-256 对账
   - `cycles-render` / `cycles-status`：Blender 4.x Cycles GPU 外部棚拍渲染（`render.external`）

## 方式二：双边 CLI / MCP 协同脚本（`arachne_workflow_bridge.py`）

```powershell
# 查看 Arachne 与 wt-custom-skin 双边环境及工程列表
python .\arachne_workflow_bridge.py status

# 一键打包、校验并向运行中的 Arachne 暂存插件
python .\arachne_workflow_bridge.py stage-plugin --install

# 按 Arachne 工作流规则（原图 × 2，长边最高 4096）计算每张贴图目标分辨率
python .\arachne_workflow_bridge.py size-plan <unpacked_textures_dir>

# 验收三方一致性（UserSkins 目录 + 工程旁归档副本 + 发布 ZIP 的文件名与 SHA-256）
python .\arachne_workflow_bridge.py audit-delivery --userskins-dir <UserSkins/skin> --archive-dir <archive_copy> --zip-path <skin.zip> --unit-id <unit_id>
```
