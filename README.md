<p align="center">
  <img src="docs/assets/logo.svg" alt="拾课 Logo" width="88" height="88">
</p>

<h1 align="center">拾课</h1>

<p align="center">
  <strong>面向中国药科大学（CPU）同学的 Windows 本地优先（Local-First）课堂实录整理、离线语音转写、悬浮联动阅读与可追溯 AI 笔记工作台</strong>
</p>

<p align="center">
  <code>v1.2.2</code> · <code>Windows 10/11 x64</code> · <code>AGPL-3.0-or-later</code> · <code>100% 本地优先 / 无 Key 离线可用</code>
</p>

<p align="center">
  <a href="https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/LectureDesk-1.2.2-windows-x64-setup.exe"><img src="https://img.shields.io/badge/%E4%B8%80%E9%94%AE%E4%B8%8B%E8%BD%BD-Windows_%E5%AE%89%E8%A3%85%E7%89%88_(setup.exe)-0f766e?style=for-the-badge" alt="一键下载 Windows 安装版"></a>
  <a href="https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/LectureDesk-1.2.2-windows-x64-portable.zip"><img src="https://img.shields.io/badge/%E4%B8%80%E9%94%AE%E4%B8%8B%E8%BD%BD-Windows_%E4%BE%BF%E6%90%BA%E7%89%88_(portable.zip)-1e293b?style=for-the-badge" alt="一键下载 Windows 便携版"></a>
  <a href="https://github.com/Cyc-io/lecture-desk/releases/tag/v1.2.2"><img src="https://img.shields.io/badge/%E6%9F%A5%E7%9C%8B%E5%85%A8%E9%83%A8%E9%99%84%E4%BB%B6-v1.2.2_Releases-475569?style=for-the-badge" alt="查看 v1.2.2 Releases"></a>
</p>

---

> **合规声明**：本项目独立开源运行，仅用于整理**本人已获授权**的课堂录播、本地音视频与个人学习资料；不抓包、不逆向校园内部接口、不绕过 DRM 保护。反馈问题请先使用顶栏「更多 → 一键导出诊断日志」生成脱敏报告，切勿上传 API Key、Cookie、登录凭据或真实课堂素材。

---

## 界面预览（脱敏合成演示数据）

| 工作台（离线高速解析两个入口 · 浅色模式） | 沉浸式阅读器（KaTeX 公式 · 章节 · 参考课件） |
| :---: | :---: |
| ![工作台](docs/assets/screenshots/01-dashboard-light.png) | ![沉浸式阅读器](docs/assets/screenshots/03-reader-light.png) |

| 提取课件（视频画面整理版 PDF 预览与筛选） | 曜石深色模式（晚间护眼复习） |
| :---: | :---: |
| ![提取课件弹窗](docs/assets/screenshots/04-slide-deck-modal.png) | ![深色阅读器](docs/assets/screenshots/05-reader-dark.png) |

| 课程资料库（多选课次一键生成期末复习总结） | 多格式离线导出（MD / Word / PDF / 字幕 / 提取课件） |
| :---: | :---: |
| ![课程资料库](docs/assets/screenshots/02-library-review.png) | ![多格式导出](docs/assets/screenshots/06-export-formats.png) |

---

## 核心特性（v1.2.2）

阅读页和视频库使用同一套播放控件。按 **←** 回退 5 秒，短按 **→** 快进 5 秒，长按 **→** 临时切换到 3 倍速，松开恢复原速。全屏时可在侧边查看或收起关联笔记。

视频库可按搜索结果批量删除下载文件，保留关联的笔记、逐字稿和 PPT。Windows 版启动时隐藏命令窗口，窗口使用拾课图标。

1. **全新极简工作台与高效阅读体验**
   - 重新设计浅色手稿风与深色护眼主题排版，简化高频入口与导航层级，支持桌面端与窄屏自适应，彻底告别冗余卡片堆砌。
   - **长笔记阅读与悬浮视频联动**：支持原位停靠 / 可拖拽悬浮小窗 / 浏览器画中画切换，向下翻阅笔记时自动浮窗陪看，搭配章节滚动高亮、时间线导航与「一键回到顶部」。

2. **多模型配置方案与安全切换器（Model Harness）**
   - 支持保存多套 OpenAI 兼容模型配置方案，在顶栏菜单或生成笔记前一键切换方案、测速连通或切回「纯本地离线模式」。
   - Windows 下通过 **DPAPI** 按 Base URL 维度独立加密绑定密钥，绝不跨服务商地址复用密钥，零明文泄露。

3. **离线高速解析优先 + 统一音视频导入**
   - 主要适配**中国药科大学（CPU）智教云（`ylb.cpu.edu.cn`）**，同时兼容常见高校网课与本地音视频文件。
   - 两个入口：「云课堂（推荐校园网/VPN 获取授权录播，含个人每周课表按星期与节次自动匹配课程名）」「本地音视频（拖拽与批量导入 `MP4 / MP3 / WAV / M4A / AAC / FLAC / OGG`，纯音频自动跳过抽帧与 OCR）」。
   - 三种模式：极速文字模式（音频优先）、完整图文模式（并行 ASR + 稀疏 PPT 采样 + 本地 WinRT OCR）、仅保存素材模式（绝不调用付费模型）。
   - **无 Key 纯本地离线可用**：未配置大模型 API Key 时仍可完整离线完成转写、自动章节划分、提取课件 PDF、字幕导出与本地期末复习汇编。

4. **自动还原课堂 PPT（「提取课件」，视频画面整理版）**
   - 直接复用已提取的高清关键帧与 OCR（不重复解码视频），突破 8 张限制。
   - 自动过滤黑屏、纯教师摄像头、播放器控制条与角落 PIP 干扰，保留逐步动画完整页、板书批注及跨章节重现页面。
   - 默认提供稳妥的「整帧去重」，可选开启「自动识别与裁剪 PPT 区域」开关防误裁边缘公式；支持弹窗预览、移除/恢复页面。
   - 云课堂优先选带 PPT 或屏幕标识的视角。也可在「PPT 画面来源」手动选择。阅读页和导出页支持导出图片版 PPTX，每页一张截图。
   - 支持导出**纯课件 PDF**（原比例不拉伸、长边 ≤ 1600px、JPEG 85 控体积）与**课件图片 + 对应课堂讲解 PDF**（仅含真实课堂内容，不由 AI 补全）。

5. **上传原始参考课件辅助理解**
   - 支持附加 `PDF`、`PPTX`、`TXT`、`Markdown` 参考课件（纯本地轻量解析，**无需 Microsoft Office**，不执行 VBA 宏或外部链接）。
   - 自动进行跳页/重复讲解页码匹配（纯音频同样支持），利用课件专业词汇进行保守语音纠错（**原始逐字稿与纠错结果分别保留**），置信度不足自动降级为普通参考资料。
   - 内置 `<COURSEWARE_UNTRUSTED>` Prompt 注入隔离，默认仅向 AI 发送匹配相关片段（支持切换「仅本地匹配，不发给外部 API」）。

6. **跨课次合并与期末复习总结**
   - 在课程资料库多选同一门课程的多节已有笔记即可「生成复习总结」，仅复用已有笔记与素材（不重下视频、不重跑 ASR/OCR，不引入向量库或 RAG）。
   - 生成前诚实预估调用次数、Token 与费用（未配价格时明确说明无法估算）；涵盖知识框架、核心知识点、名词解释、重点公式、易混淆对照、老师强调考点、高频重复内容与考前速记 8 大栏目。
   - 支持持久化单课摘要增量复用与无 Key 纯本地离线汇编，绝不覆盖原始课堂笔记。

7. **自动章节划分、本地资料库与多格式离线导出**
   - SQLite WAL + FTS5 trigram 连续中文全文搜索，分屏 Markdown + KaTeX 公式编辑、乐观锁冲突保护、历史版本无损恢复、回收站二次确认删除。
   - 离线导出 **Markdown / Obsidian ZIP**（单课与整门课合集，统一 `$ / $$` 公式）、**SRT / WebVTT / TXT / 时间戳 Markdown**、**Word (.docx 原生 OMML 公式)**、**A4 PDF**、**提取课件 PDF** 与**独立离线 HTML**。

8. **安全存储、人话报错与独立存储管理**
   - 服务严格仅监听 `127.0.0.1`（Windows 独占端口绑定 + `Host`/`Origin`/`X-Lecture` + CSP 校验）；Windows 下使用 **DPAPI** 加密保存 API Key（更换 Base URL 自动 fail-closed）。
   - 顶栏「更多」菜单提供「一键导出脱敏诊断日志」与「一键清理缓存」，设置中心提供 8 类空间统计、版本信息与只读安全更新检查。

---

## Windows 下载与安装

> **无需安装 Python 或 Node.js**，下载后直接运行即可（内置 LGPL-2.1+ FFmpeg 8.1.3 与 PyAV 18.1.1 源码编译解码库；同页提供对应源码与哈希校验）。

- **[一键下载 Windows 安装版 (`LectureDesk-1.2.2-windows-x64-setup.exe`)](https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/LectureDesk-1.2.2-windows-x64-setup.exe)**（推荐 · 免管理员权限安装，自动创建桌面快捷方式，用户数据位于 `%LOCALAPPDATA%\LectureDesk\data`，升级前建议备份数据）。
- **[一键下载 Windows 便携版 (`LectureDesk-1.2.2-windows-x64-portable.zip`)](https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/LectureDesk-1.2.2-windows-x64-portable.zip)**（完整解压至可写目录后双击 `LectureDesk.exe` 即可运行，升级时请保留程序目录下的 `data\` 数据文件夹）。
- [项目源码](https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/lecture-desk-source.zip) · [FFmpeg 与 PyAV 对应源码及构建脚本](https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/LectureDesk-1.2.2-third-party-corresponding-source.zip) · [审计报告](https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/LectureDesk-1.2.2-windows-x64-audit.json) · [SHA-256 校验清单](https://github.com/Cyc-io/lecture-desk/releases/download/v1.2.2/SHA256SUMS.txt)
- [全部版本](https://github.com/Cyc-io/lecture-desk/releases) · [更新日志](CHANGELOG.md) · [已知限制](docs/KNOWN_ISSUES.md)

> **关于未签名提示**：开源版本目前未购买商业代码签名证书。Windows SmartScreen 首次提示时，请点击 **「更多信息 → 仍要运行」**，并确认下载自官方 GitHub Releases 且通过 `Get-FileHash <文件> -Algorithm SHA256` 核对 `SHA256SUMS.txt` 一致。

---

## 新手使用教程

获取学校云课堂视频前，请连接校园网或学校 VPN。校外网络或手机热点可能无法访问录播页面，本地导入不受影响。

在「工作台 → 云课堂」点击「登录并同步课程」。首次使用或认证过期时，请在学校的 `id.cpu.edu.cn` 窗口完成登录。拾课不接收校园密码，登录状态由本机专用浏览器保留。登录后，拾课先列出学校「课堂实录」当前学期菜单中的课程。选择一门课后才会加载它的回放，切换课程会清空课次勾选。若需查看其他学期，请在学校窗口切换学期，再点「刷新课程目录」。勾选「仅下载 MP4」可将授权视频保存到视频库。下载完成前请保留学校窗口。

1. **首次启动体检**：打开控制台后可在「设置与诊断 → 环境诊断与报告」一键检查浏览器、音频设备与目录权限。
2. **准备本地语音模型（一次性，约 239 MB）**：
   - 在「设置与诊断 → 本地语音模型下载」点击「下载 / 续传模型」（仅从 `huggingface.co` / `hf-mirror.com` 下载并强制校验 SHA-256，支持断点续传）；
   - 校园网受限时可手工下载 `model.int8.onnx` 与 `tokens.txt` 后在同页面「离线导入」。
3. **配置 AI 对话模型（可选，无 Key 也可纯离线使用）**：
   - 在顶部模型菜单进入「API 设置」，填写方案名称、OpenAI 兼容的 **Base URL**、**API Key** 和 **模型 ID**，点击「保存并激活方案」。同一地址换模型时可复制方案并留空密钥。
   - 顶部菜单可切换已保存方案、快速测速或选择「仅本地离线」。测速会先请求模型列表，必要时会发送一条极短的测试对话，可能产生费用。
   - 阅读器生成弹窗可单独选择本次方案，不改变全局选择。切换方案会重置视频上传勾选和授权。纯离线时保留本地素材和逐字稿，选择具体方案后才能生成 AI 笔记。
   - 示例配置：
     - 阿里百炼：`https://dashscope.aliyuncs.com/compatible-mode/v1` · `qwen-plus`
     - DeepSeek：`https://api.deepseek.com/v1` · `deepseek-chat`
     - 本机 Ollama / vLLM：`http://127.0.0.1:11434/v1`（无需 Key）
4. **开始整理课堂**：在「工作台」选择云课堂快速解析、拖拽导入本地音视频（可选附加参考课件）；完成后在「课程资料库」阅读、编辑、提取课件 PDF、导出多种格式或勾选多节课次生成期末复习总结。

---

## 隐私与数据安全

- **本地数据目录**：所有用户资料保存在 `data/`（配置、笔记、SQLite 索引、模型、浏览器登录态、日志与导出），切勿打包或上传给他人。
- **最小化外发原则**：音频文件永不上传至大模型；参考课件默认仅发送与课堂匹配的相关片段（并支持设为「仅本地匹配」零外发）；未配置 API Key 或选择「仅保存素材」时零外部模型请求。
- **更新检查安全**：仅向官方 GitHub Releases API 发起只读检查，绝不自动下载或静默执行远程安装程序，离线环境下自动跳过不影响启动。
- 详见 [SECURITY.md](SECURITY.md)。

---

## 源码运行与开发指南

适用于开发者或希望自行构建客户端的用户（详见 [docs/BUILD_GUIDE.md](docs/BUILD_GUIDE.md) 与 [CONTRIBUTING.md](CONTRIBUTING.md)）：

```powershell
# 1. 准备 64 位 Python 3.12 与 Node.js 24，双击 start.bat 或手动安装：
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
npm ci

# 2. 启动本地控制台
.\.venv\Scripts\python.exe -X utf8 launcher.py

# 3. 运行全套验证测试
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe -X utf8 smoke.py

# 4. 构建 Windows 便携版 EXE + ZIP（需使用不含 PyPI av 的独立构建环境，详见 docs/BUILD_GUIDE.md）
py -3.12 -m venv .build-venv
.\.build-venv\Scripts\python.exe -m pip install -r packaging\windows-requirements.txt
.\.build-venv\Scripts\python.exe -X utf8 packaging\build_windows.py
```

---

## 常见问题（FAQ）

**云课堂打不开或视频获取超时怎么办？** 遇到 `ERR_CONNECTION_RESET` 时，先确认校园网或学校 VPN 可用，检查网络代理是否影响校园域名。默认从云课堂首页跳转登录。若首页暂时不可用，可点击「备用统一认证入口」。等待登录超过三分钟后，登录成功可再点一次同步。请勿复制或分享带票据的回调链接。

**Astra 视频分析提示连接中断怎么办？** 如果视频已上传，但提交分析时出现 `RemoteProtocolError`，服务端可能已经收到请求。请先核对服务商的用量和 Files 中的临时视频，再决定是否重试。拾课不会自动重发分析请求。

使用 OpenAI 官方接口时，拾课采用[后台模式](https://developers.openai.com/api/docs/guides/background)。服务端会临时保存响应数据。收到任务编号后，拾课最多查询 30 分钟，网络短暂中断时只重试查询。取消或停止查询时会尝试终止云端任务，并清理临时视频。其他兼容接口仍使用同步请求。

- **Q：端口被占用怎么办？**
  程序默认自动分配随机空闲端口（`--port 0`）。若手动指定端口冲突，会给出清晰中文提示；关闭已运行的 拾课 窗口或改用 `--port 0` 即可。
- **Q：没有大模型 API Key 能用吗？**
  完全可以。本地离线语音转写、稀疏 PPT 抽帧与本地 OCR、自动规则章节划分、提取课件 PDF、SRT/WebVTT/TXT/MD 导出与纯本地期末复习汇编均无需 API Key。
- **Q：「提取课件」导出的 PDF 或 PPTX 可以像原 PPT 一样直接编辑文字吗？**
  不可以。「提取课件」明确为**视频画面整理版 PDF 或 PPTX**，只整理视频中实际出现的课件画面与板书，不宣称恢复原始可编辑 `.pptx`。
- **Q：纯扫描图片型 PDF 参考课件能提取文字吗？**
  暂不支持直接提取纯扫描图片 PDF 的文字，请使用文字版 PDF / PPTX / TXT / Markdown。

---

## 已知限制

详见 [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) 与 [docs/FINAL_AUDIT.md](docs/FINAL_AUDIT.md)。

---

## 贡献与开源许可

- 贡献指南请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 第三方组件、字体、FFmpeg/PyAV 与模型权重许可边界详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 本项目采用 **AGPL-3.0-or-later** 开源许可，详见 [LICENSE](LICENSE)。
