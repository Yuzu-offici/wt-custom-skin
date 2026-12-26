# Contributing to `wt-custom-skin` / 贡献指南

Thank you for your interest in contributing to `wt-custom-skin`!  
感谢关注并参与 `wt-custom-skin` 开源项目贡献。

## Development Environment / 开发环境

1. **War Thunder** (for local template `.blk` / `.grp` testing; never commit game assets).
2. **Blender 4.2 LTS+** with `Pillow`, `numpy`, and `opencv-python` installed in Blender's bundled Python.
3. **`wt-unpack`** for glTF 2.0 + raw texture extraction.
4. Run the built-in health check after cloning:
   ```powershell
   python .\skills\wt-custom-skin\scripts\wt_env.py --doctor
   ```
5. Sync local changes into your Antigravity plugin folder before testing:
   ```powershell
   .\install.ps1
   ```

## Non-Negotiable Technical & Legal Guidelines / 核心规范红线

- **Classic DX9 `A8R8G8B8` Only**: Never export `DX10` extended-header DDS (`BC7` etc.) for War Thunder `UserSkins`. Always use `wt_skin_toolkit.write_dx9_dds()`.
- **Zero Hardcoded Personal Paths**: All paths (War Thunder, Blender, `wt-unpack`, work directory) must resolve through `scripts/wt_env.py`.
- **Clean-Room Apache-2.0 Licensing**: This repository is licensed under Apache-2.0. Do **not** copy GPL/AGPL or proprietary code from third-party projects into this repository.
- **Zero Game Assets or Copyrighted Artwork**: Never commit unpacked `.grp`, `.dds`, `.gltf`, `.bin`, `.blend`, or copyrighted reference artwork into Git.
- **UserSkins Hygiene**: Preview renders, concept boards, `qc_report.json`, and `delivery_receipt.json` must remain in the workspace directory—never inside `UserSkins/<skin>/`.

## Submitting Changes / 提交流程

1. Fork this repository and create a feature or bugfix branch from `main`.
2. Ensure all Python scripts compile cleanly:
   ```powershell
   python -m py_compile .\skills\wt-custom-skin\scripts\*.py
   ```
3. Verify your changes on at least one real ground or air vehicle (or automated unit tests) and verify `verify_skin_delivery()` passes for any deployment changes.
4. Open a Pull Request describing the motivation, changes made, and test results.

## Reporting Bugs & Suggesting Features / 反馈问题与建议

- Use the **Bug Report** issue template and attach `wt_env.py --doctor` output, target `unit_id`, and error logs (redact personal usernames if needed).
- Use the **Feature Request** issue template for new vehicle families, livery patterns, PBR presets, or workflow improvements.
