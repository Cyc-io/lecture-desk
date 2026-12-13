# Lecture Desk 构建与打包指南（Windows x64）

本文档说明如何从源码复现构建 Windows 独立客户端（便携版 ZIP、可选 Inno Setup 安装包）以及纯源码白名单发布包。

## 一、构建环境要求

- **操作系统**：Windows 10 / 11 (64-bit)
- **Python**：64 位 Python `3.12.x`（带 `tkinter`）
- **Node.js**：Node.js `24.x` / `npm`（用于准备离线 KaTeX 与 markdown-it 资源）
- **可选安装器编译器**：[Inno Setup 6](https://jrsoftware.org/isinfo.php)（`ISCC.exe`，未安装时自动跳过 `setup.exe`，仍正常产出便携版 ZIP；GitHub Actions `windows-latest` 默认预装 Inno Setup 6）

## 二、准备依赖

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
npm ci --no-audit --no-fund
```

## 三、构建 Windows 独立客户端

```powershell
.\.venv\Scripts\python.exe -X utf8 packaging\build_windows.py
```

构建产物位于 `dist/`：
1. `dist\LectureDesk\LectureDesk.exe`：PyInstaller `onedir` 便携目录（内含 `portable.marker`、`LICENSE`、`THIRD_PARTY_NOTICES.md`、`web/`、离线 KaTeX 字体与全部 DLL，不含任何 `data/` 或模型权重）。
2. `dist\LectureDesk-<version>-windows-x64-portable.zip`：Windows x64 便携版压缩包。
3. `dist\LectureDesk-<version>-windows-x64-setup.exe`（若本机已安装 Inno Setup 6）：普通用户免管理员安装程序，写入 `installed.marker`，默认数据目录为 `%LOCALAPPDATA%\LectureDesk\data`，升级不会覆盖已有笔记与模型。
4. `dist\SHA256SUMS.txt`：全部产物的 SHA-256 校验清单。

## 四、脱离源码目录独立验收

```powershell
$stage = Join-Path $env:TEMP "LectureDesk 中文验收"
Expand-Archive dist\LectureDesk-*-windows-x64-portable.zip -DestinationPath $stage -Force
& "$stage\LectureDesk\LectureDesk.exe" --version
& "$stage\LectureDesk\LectureDesk.exe" --smoke-boot
```

输出 `SMOKE_BOOT_OK v1.0.0-rc.1 (portable)` 且退出码为 `0` 即表示打包客户端可脱离源码与开发环境独立启动。

## 五、构建纯源码白名单发行包

```powershell
.\.venv\Scripts\python.exe -X utf8 pack.py
```

输出 `dist\lecture-desk-source.zip`（严格白名单，绝不包含 `.git/`、`data/`、`.venv/`、`node_modules/`、`dist/` 或模型权重）。

## 六、代码签名说明

当前开源版本**未进行商业代码签名**。请勿使用自签名证书伪造受信任状态或引导用户关闭 Windows 安全防护；正式发布时请在 Release Notes 中附带 `SHA256SUMS.txt` 供用户校验。
