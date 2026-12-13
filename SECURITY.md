# 安全策略（Security Policy）

## 安全设计边界

- **仅本机回环监听**：控制台 HTTP 服务严格绑定 `127.0.0.1`（Windows 启用 `SO_EXCLUSIVEADDRUSE` 防止端口劫持），所有 `POST /api/*` 强制校验 `Host`、`Origin` 与 `X-Lecture: 1` 及 CSP 策略。
- **密钥与登录态保护**：
  - Windows 下 API Key 使用当前用户 **DPAPI** 加密保存（`apiKeyEncrypted` + `apiKeyEndpoint`），更换 Base URL 自动 fail-closed，不复用旧密钥。
  - 专用浏览器登录态保存在本地 `data/browser_profile/`，不转发至第三方模型服务或外部 URL。
- **课件与模型安全**：
  - 参考课件（PDF/PPTX/TXT/MD）仅执行只读纯文本提取，**不执行宏、外部链接或嵌入程序**，并通过 `<COURSEWARE_UNTRUSTED>` / `<MATERIAL_UNTRUSTED>` 实现 Prompt 注入隔离。
  - 本地语音模型下载强制白名单 HTTPS 源与 SHA-256 校验。
- **未签名二进制说明**：
  - 开源发布的 `LectureDesk.exe` 目前未购买商业代码签名证书。请务必仅从官方 [GitHub Releases](https://github.com/Cyc-io/lecture-desk/releases) 下载，并使用发布的 `SHA256SUMS.txt` 校验文件完整性。

## 报告安全漏洞

如果你发现安全隐患（如路径穿越、本地提权、密钥泄漏、Prompt 注入逃逸或依赖漏洞）：

1. **请勿**在公开 Issue 中直接披露可复现的攻击细节或上传个人 `data/` 目录。
2. 请通过 GitHub Repository 的 **Security Advisories（Private vulnerability reporting）** 或联系维护者私下提交报告。
3. 报告中请附带影响版本、复现步骤与脱敏诊断信息，维护者将尽快核实并发布修复版本。
