## Summary / 改动摘要
简要说明本次 PR 的目标、改动范围与解决的问题：

- [ ] Bug fix / 问题修复
- [ ] New feature / 新功能或新风格预设
- [ ] Documentation / 文档与指引更新

## Verification / 测试验证
描述你在哪款载具或测试脚本上验证了本次修改：

- 测试载具 / 测试脚本：
- 验证结果（含 6 视图预览或 `verify_skin_delivery()` 校验状态）：

## Checklist / 提交前自检
- [ ] 所有 `.py` 脚本通过 `python -m py_compile` 语法检查
- [ ] 严格遵守经典 128 字节 DX9 `A8R8G8B8` 规范（无 `DX10` 扩展头；陆战 `Alpha=0` 且保留镂空网 Alpha，空战 `Alpha=255`）
- [ ] 无硬编码个人路径、个人账号信息或游戏解包原始资产（`.grp`/`.dds`/`.gltf`/`.blend`）
- [ ] 未向 `UserSkins/` 目标目录写入预览 `.png` 或临时调试文件
- [ ] 遵守仓库 Apache-2.0 开源协议（无拷贝第三方 GPL/专有源码）
- [ ] 已同步更新相关文档（`SKILL.md` / `README.md` / `references/`，如适用）
