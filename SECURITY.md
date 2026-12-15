# 安全策略（Security Policy）

## 安全设计边界

- **仅本机回环监听**：控制台 HTTP 服务严格绑定 `127.0.0.1`（Windows 启用 `SO_EXCLUSIVEADDRUSE` 防止端口劫持），所有 `POST /api/*` 强制校验 `Host`、`Origin` 与 `X-Lecture: 1` 及 CSP 策略。
- **密钥与登录态保护**：
  - Windows 使用当前用户 **DPAPI** 将规范化 Base URL 与密钥一起加密，按地址存入 `apiKeyEntries`。读取时再次校验密文内的地址。协议、非默认端口或路径不同的地址不共享密钥。当前地址的密文和地址同时保留在 `apiKeyEncrypted` 和 `apiKeyEndpoint`。
  - 旧版单配置自动转为默认方案。旧版明文密钥须在设置中显式迁移或清除。删除方案会保留该地址的密钥，如需移除，请先勾选「清除已保存的密钥」并保存，这会影响同地址的所有方案。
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
