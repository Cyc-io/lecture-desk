# 拾课 v1.2.2 已知限制

## 安装与升级

[发布页](https://github.com/Cyc-io/lecture-desk/releases/tag/v1.2.2) 已提供 Windows x64 安装版和便携版。程序未签名，SmartScreen 可能提示未知发布者。运行前请用 PowerShell 的 `Get-FileHash -Algorithm SHA256 -LiteralPath <文件>` 核对同版 `SHA256SUMS.txt`。

尚未确认安装版从旧版本覆盖升级后的数据保留情况。升级前请备份安装版的 `%LOCALAPPDATA%\LectureDesk\data` 或便携版程序目录下的 `data`。打包程序已检测到窗口图标，仍需在用户桌面确认任务栏显示效果。

## 云课堂与模型

- 课程同步与下载依赖学校登录状态、网络和播放器页面。加载期间请保持学校窗口打开。无法读取或受 DRM 保护的内容可能无法保存。
- 合成短样本和模拟接口测试无法覆盖真实 90 分钟校园课程及商业模型计费流程。这两项仍缺少完整端到端验收。
- 工作台已移除录制入口。底层独立音轨实验仅有[合成音频测试](../P0_AUDIO_ISOLATION_HANDOFF.md)记录，真实播放器长时间运行仍待验证。

## 课件识别与导出

- 课件 PDF 和图片版 PPTX 来自视频画面。PPTX 每页是一张图片，无法还原原稿中的可编辑文字、公式和动画。视频缺页、遮挡或模糊也会影响导出。
- Windows 本地 OCR 依赖 WinRT OCR 组件和对应语言包。识别错误仍可能影响章节标题。参考 PDF 通过 `pypdf` 提取文字层，纯扫描页不会自动执行 OCR。
- v1.2.2 本地测试中，Edge 的笔记 PDF 导出曾失败，切换到 Chrome 后测试通过。Edge 下的稳定性仍需复测。

历史记录见[测试报告](TEST_REPORT.md)和[构建审计](FINAL_AUDIT.md)。
