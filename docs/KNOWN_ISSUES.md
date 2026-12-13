# 已知限制与待实测项（Known Issues & Limitations）

本文档如实记录当前候选版 `v1.0.0-rc.1` 的已知边界，不隐瞒未实测场景。

1. **未包含真实长课与真实付费 API 端到端实测**
   - 本候选版的离线解析、提取课件、参考课件匹配、跨课次复习与性能评估均基于本地合成短样本（4～60 秒）与 Mock AI 接口完成，**尚未在真实 90 分钟校园录播课与真实商业模型 API 上完成完整端到端验收**。

2. **Windows 客户端未代码签名**
   - `LectureDesk.exe`（及由 Inno Setup 构建的 `setup.exe`）为开源未签名构建。Windows Defender SmartScreen 首次运行可能提示「未知发布者」。请仅从官方 GitHub Releases 下载并核对 `SHA256SUMS.txt`。

3. **本地未安装 Inno Setup 时不产出 `setup.exe`**
   - 本机环境未安装 Inno Setup 6，因此本地仅实际构建并验证了 `LectureDesk-1.0.0-rc.1-windows-x64-portable.zip`；完整的 `packaging/LectureDesk.iss` 已纳入 `.github/workflows/release.yml`，将在 GitHub Actions `windows-latest`（预装 Inno Setup 6）中自动构建并随 Draft Release 产出 `setup.exe`。

4. **「提取课件」为视频画面整理版**
   - 「提取课件」仅复用课堂视频中实际出现的高清关键帧整理去重并导出 PDF，**不宣称恢复原始可编辑 `.pptx`**，也不会使用 AI 凭空补全画面。可选「自动识别与裁剪 PPT 区域」默认关闭（默认整帧去重以防误裁边缘公式或板书）。

5. **本地 OCR 与参考 PDF 边界**
   - Windows 本地 PPT OCR 依赖系统内置 WinRT `OcrEngine` 及已安装的中文/英文语言包；如系统精简了 OCR 组件，可安装可选依赖 `rapidocr-onnxruntime` 或使用参考课件/手工补充文本。
   - 参考课件 PDF 解析使用 `pypdf` 提取文字层，**暂不支持对纯扫描图片型 PDF 自动执行 OCR**。

6. **实验性多课独立音轨并行录制**
   - 依赖浏览器 `HTMLMediaElement.captureStream()`，已在本地合成双 Chrome 标签页（440 Hz / 880 Hz / 1337 Hz）通过 FFT 零串音验证，但尚未在真实校园播放器长期实测，默认保持关闭；不支持时严格失败关闭，绝不静默回退系统混音。

7. **部分受加密/DRM 保护的云课堂视频流**
   - 本项目严格不绕过 DRM 或抓包逆向；无法离线解析的受保护课程会明确提示原因并引导使用「实时后台挂课」兼容模式。
