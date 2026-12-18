# Windows 发布维护

以下路径均相对源码根目录。本项目的开发和文档整理有 Codex（AI）参与。发布前请按[发布清单](RELEASE_CHECKLIST.md)核对实际产物和测试记录。

1. 比较 `package.json`、目标标签和待发布提交。用 `git rev-parse <标签>^{commit}` 确认标签指向已通过 CI 的提交。
2. 在 GitHub Actions 中手动运行 `.github/workflows/release.yml`，选择对应版本，检查 Windows 构建日志和 Release 草稿。
3. 下载草稿中的安装包、便携包、项目源码、第三方对应源码、审计 JSON 和 `SHA256SUMS.txt`。用 PowerShell 的 `Get-FileHash -Algorithm SHA256 -LiteralPath <文件>` 逐项比对清单，确认附件名与版本一致。
4. 发布后，从 [Releases](https://github.com/Cyc-io/lecture-desk/releases) 检查下载入口。README 中带版本号的文件应链接到同一标签下的附件。
