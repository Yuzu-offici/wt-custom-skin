# Security Policy / 安全策略

## Supported Versions / 支持版本

| Version / 版本 | Supported / 是否提供安全更新 |
| -------------- | ---------------------------- |
| `1.7.x`        | :white_check_mark: Yes       |
| `< 1.7.0`      | :x: No                       |

## Security Scope / 安全边界说明

`wt-custom-skin` runs local Python and Blender scripts invoked by an AI coding agent or CLI user:

- Scripts only read/write within configured workspace directories and the War Thunder `UserSkins/` folder.
- No telemetry, credential collection, or unauthorized network uploads are performed by the core pipeline.
- Offline HTML tools (`handbook.html`, `studio_preview.html`) are self-contained and require no external CDN execution.

## Reporting a Vulnerability / 上报安全漏洞

If you discover a security vulnerability (for example: command injection via untrusted `.blk` / `skin_spec.json` inputs, path traversal outside target `UserSkins` / workspace directories, or unsafe subprocess execution):

1. **Do not** disclose exploit details in a public Issue before maintainers have had a chance to investigate.
2. Report it privately using GitHub **Security → Advisories → Report a vulnerability** on this repository (`https://github.com/Yuzu-offici/wt-custom-skin/security`), or open a minimal issue asking to establish a private channel.
3. Please include reproduction steps, affected script/version, and potential impact. Maintainers will acknowledge and respond as promptly as possible.
