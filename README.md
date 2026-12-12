# Lecture Desk · 课堂实录

[下载 Windows 源码体验版 v0.1.0-beta.1](https://github.com/Cyc-io/lecture-desk/releases/download/v0.1.0-beta.1/lecture-desk-source.zip) · [反馈问题](https://github.com/Cyc-io/lecture-desk/issues)

已有视频可直接导入，不用等整堂课播放完。支持本地 MP4、已授权的 HTTPS 视频直链和系统录屏。安装后导入和提取素材可以在本机完成，点「生成笔记」才会请求模型。

## 免录屏导入

填写课程名，选择学科，点击「选择本地 MP4」。也可以粘贴有权下载的 HTTPS 文件地址，点击「从直链导入」。等待进度完成后，可在课程目录查看时长和打点，配置模型并生成笔记。导入过程中请保持服务运行，预留足够磁盘空间。

- 文件上限 8 GiB，支持常规自包含、未加密 MP4。只处理第一路视频与第一路音频。PyAV 在本机解码，音频转为 16 kHz 单声道 WAV，每约两分钟分段，每秒采样视频并筛选稳定板书。导入时不支持 F9。
- 直链须能在公网 IPv4 的 HTTPS 443 端口直接返回文件。不会附加浏览器登录信息、跟随重定向或保存链接。不支持校园登录票据、播放页、直播流或受保护的视频。请勿粘贴登录链接。如平台允许下载，请先保存到本地后导入。
- 视频会临时复制到资料目录，正常完成或处理报错后清除副本。异常退出可能留下临时文件。原始文件保持不变，提取的音频和板书会保留。请只处理可信且获授权的素材，避免导入含学生面部或个人资料的画面。
- 反馈问题时请提供系统版本、操作步骤和脱敏的错误信息。请勿上传真实课堂素材、密钥或带签名的链接。

在 Windows 上框选视频或幻灯片，记录系统播放声音、稳定板书和重点时间。停止后可手动调用 OpenAI 兼容服务生成 Markdown 笔记，离线预览公式或导出单文件 HTML。无需账号、桌面宿主或数据库。

## 一键启动

准备 Windows 10/11、Python 3.12 x64（安装 Python Launcher 和 Tcl/Tk）、Node.js 24（含 npm）及现代浏览器。将源码解压到有写权限的本地目录。双击 `start.cmd`，或在本目录运行以下命令。

```powershell
.\start.cmd
```

首次启动需要联网从 PyPI 和 npm 安装依赖，创建本目录的 `.venv` 和 `node_modules`。之后依赖清单未变可离线启动。脚本自动打开浏览器。若要自己打开页面，可指定端口并关闭自动打开功能。

```powershell
.\start.cmd --headless --port 18765
# 浏览器打开 http://127.0.0.1:18765
```

省略端口会自动分配空闲端口，实际 URL 显示在终端。每个资料目录只运行一个实例。关闭浏览器不会停止录制。先点「停止录制」，等生成完成，再在终端按 Ctrl+C 退出。重装环境时可移走本目录的 `.venv` 和 `node_modules` 后重启，保留 `data`。

## 使用

1. 取得录制许可，在系统默认播放设备上播放课程。录制使用 WASAPI 环回，采集该设备上所有应用的声音，不采麦克风。检查音量读数，关闭无关通知。
2. 输入课程名，选择数理推导、通用、生化医药或编程。点「框选区域」，拖出至少 32 × 32 像素的矩形，Esc 取消。将控制台移出选区，保持目标可见。录制使用固定屏幕坐标，窗口移动、最小化或遮挡都会影响结果。
3. 点击「开始录制」。按 F9 或点「打点」记录重点。全局快捷键被占用时，回到本页按 F9 或用按钮。只保留稳定且有变化的清晰板书，不保存连续视频。
4. 停止后按课程名和日期浏览记录。打开「API 设置」，保存后选择一节课，点「生成笔记」，核对目标服务再确认。生成失败可保留原始资料重试，重试会重新调用模型，可能重复计费。
5. 预览报告、板书文字与转写。支持 Markdown 和 KaTeX，如 `$x^2$` 和 `$$\int_0^1 x\,dx$$`。点「导出 HTML」下载含内联样式和字体的静态文件，可断网打开。导出包含打点和转写，不附原始音频或截图。

> 截图占位 A · 录制控制台、学科和 F9 状态（使用演示课程）
>
> 截图占位 B · 课程目录、公式预览和导出（隐藏个人信息）

## 自定义 API

所有模型共用一个 Base URL 和一个可选的 Bearer API Key。模板只填地址，不检测服务能力或替换模型。按服务商控制台填写有权限的三个模型 ID，支持带斜线的名称和本地模型标签。切换地址不会沿用旧密钥。同地址留空保留，勾选清除并留空可删除。

| 模板 | Base URL 示例 |
| --- | --- |
| [百炼 DashScope 北京](https://help.aliyun.com/zh/model-studio/beijing-access-information) | `https://dashscope.aliyuncs.com/compatible-mode/v1`，按地域和工作空间调整 |
| [OpenAI](https://platform.openai.com/docs/api-reference) | `https://api.openai.com/v1` |
| [DeepSeek](https://api-docs.deepseek.com/) | `https://api.deepseek.com/v1` |
| [Ollama](https://docs.ollama.com/openai) | `http://127.0.0.1:11434/v1` |
| [vLLM](https://docs.vllm.ai/en/latest/serving/openai_compatible_server/) | `http://127.0.0.1:8000/v1` |
| 自定义 | `https://example.org/proxy/v1`，填写根路径，勿追加具体操作路径 |

| 设置 | 示例 ID | 请求协议 |
| --- | --- | --- |
| ASR | `whisper-1` | POST `audio/transcriptions`，multipart 的 model 和 WAV file，读取 text |
| VL | `gpt-4o-mini` | POST `chat/completions`，text 和 image_url，JPEG data URL，每批最多四张 |
| 文本总结 | `gpt-4o-mini` | POST `chat/completions`，文本消息，读取 choices[0].message.content |

模型名仅作示例。服务需支持本次素材涉及的全部接口。仅支持文本的端点无法独立处理有音频和板书的录制，遇到 404/400 请检查路径、模型和多图支持。可以自行运行兼容网关，按模型 ID 路由至不同后端，例如本地 Whisper 转写服务、视觉模型和文本服务。本项目不下载模型，未内置 Whisper。远程地址请用 HTTPS，HTTP 会明文传输。服务请求不跟随重定向，不读取环境代理。

## 架构

视频导入依赖 PyAV（BSD-3-Clause），随其二进制包提供的 FFmpeg 组件适用各自许可。本仓库仅发布源码，不打包这些二进制依赖。

```mermaid
flowchart LR
  UI["浏览器 · Markdown / KaTeX"] -->|"本机 HTTP"| S["Python Sidecar"]
  S --> R["Tk 框选 / Windows F9"]
  S --> V["本地 MP4 / HTTPS 直链"]
  V --> PAV["PyAV 音轨提取与板书筛选"]
  PAV --> D
  S --> E["Engine · 会话与学科预设"]
  E --> C["WASAPI + MSS + OpenCV"]
  C --> D["本机 WAV / JPEG"]
  D --> E
  E -->|"确认生成后"| P["OpenAI 兼容适配器"]
  P --> A["ASR / VL / 文本"]
  E --> N["本机笔记"]
  UI --> H["单文件 HTML"]
```

## 隐私与数据

- **不要把 API Key、config.json、录音、笔记、截图或导出文件提交到 Git。** 默认配置为本机明文 `data/config.json`。限制目录访问，不要放入共享或自动同步目录。密钥不回传给设置页。若误泄露请立即撤销密钥。
- 会话保存在 `data/notes/<会话ID>/`，包括 session.json、audio-*.wav、board-*.jpg 和生成的 note.json。关闭服务后删除相应目录即可清除本机记录。可用 `--home "D:\LectureData"` 指定另一资料目录，需自行保护。
- 录制、浏览、渲染和导出在本机完成，无 CDN。确认生成后，所选服务会收到音频、板书、课程名、打点、转写及总结所需文字。只使用可信服务，事先了解保留政策与费用。内容可能有误，请核对原始资料。
- 控制台只绑定 127.0.0.1，检查 Host、Origin 与自定义请求头。它不提供多用户身份隔离，本机程序可以访问服务。只在可信电脑运行，勿暴露端口或反向代理到公网。

## 验证、同步与发布

```powershell
.\start.cmd --smoke
```

测试在临时目录用合成输入和本机模拟接口验证开始、打点、停止、板书筛选、三个模型请求、笔记回读、密钥隔离和本地资源。无需真实密钥或录制设备。首次仍需安装依赖。真机验收可播放一段已获许可的演示视频，保持清晰页面至少三秒，按 F9，停止后检查打点、音量和板书，再用自己的兼容服务生成并断网打开 HTML。

引擎采用源码快照，运行时无上游依赖。维护者可传入上游 Python 目录，先审阅差异，确认有权引入后再同步。

```powershell
py -3.12 -X utf8 sync_core.py <上游Python目录>
py -3.12 -X utf8 sync_core.py <上游Python目录> --apply
.\start.cmd --smoke
py -3.12 pack.py
```

请用实际路径替换尖括号参数。默认仅打印差异，有差异时返回非零。同步只向本目录写入依赖清单、包初始化、采集、学科预设和适配后的 engine.py。适配会替换提供商构造、通用化选区提示并交由浏览器导出。上游结构变化时检查适配规则和差异，特别留意新依赖、隐私与许可。provider.py、服务入口、框选和 Web UI 独立维护。发布时解压 `dist/lecture-desk-source.zip`，以其中的 lecture-desk 目录作为新仓库根目录。压缩包按源码白名单生成，不含 Git 历史、运行环境或用户资料。

## 许可

本源码包采用 **AGPL-3.0-or-later**，见 [LICENSE](LICENSE)。公开前请确认有权按该许可分发复用的核心源码。仅在取得全部相关权利人对 MIT 再许可的授权后才能将整个项目改为 MIT。按 [AGPL 第 13 条](https://opensource.org/license/agpl-3.0)，若修改后通过网络与用户交互，须显著提供免费获取该版本对应源码的途径。

依赖保留各自许可。当前源码分发方式不捆绑安装包。已核对直接依赖元数据，httpx 和 pypdf 为 BSD-3-Clause，mss、markdown-it、KaTeX 为 MIT，NumPy 包含 BSD 等许可，OpenCV 和 PyAudioWPatch 涉及 Apache-2.0。上述直接依赖未发现阻止本源码分发的许可冲突。若发布二进制或打包第三方资源，另需核对实际版本、字体、PortAudio 及 [OpenCV wheel 附带的 FFmpeg](https://pypi.org/project/opencv-python-headless/) 等组件的许可、声明与源码义务。
