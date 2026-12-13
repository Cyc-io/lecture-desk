# Lecture Desk 构建与打包指南（Windows x64）

本文档说明如何从源码复现构建 Windows 独立客户端（便携版 ZIP、可选 Inno Setup 安装包）以及纯源码白名单发布包。

## 一、构建环境要求

- **操作系统**：Windows 10 / 11 (64-bit)
- 使用 Windows x64 CPython `3.12.10`，含 Tcl/Tk、开发头文件及 `libs/python3.lib`。准备 Git for Windows（含 Bash、gpg、gpgv）、curl.exe 和支持 zstd 的 Windows tar.exe。
- **Node.js**：Node.js `24.x` / `npm`（用于准备离线 KaTeX 与 markdown-it 资源）
- **可选安装器编译器**：[Inno Setup 6](https://jrsoftware.org/isinfo.php)（`ISCC.exe`，未安装时自动跳过 `setup.exe`，仍正常产出便携版 ZIP；GitHub Actions `windows-latest` 默认预装 Inno Setup 6）

## 二、准备依赖

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r packaging/windows-requirements.txt
py -3.12 -m venv .venv-test
.\.venv-test\Scripts\python.exe -m pip install -r requirements.txt av==18.1.1
npm ci --no-audit --no-fund
```

## 三、构建 Windows 独立客户端

```powershell
.\.venv\Scripts\python.exe -X utf8 packaging\build_windows.py
.\.venv\Scripts\python.exe -X utf8 packaging\audit_windows.py
.\.venv-test\Scripts\python.exe -X utf8 packaging\smoke_windows.py
```

构建产物位于 `dist/`：
1. `dist\LectureDesk\LectureDesk.exe`：PyInstaller `onedir` 便携目录（内含 `portable.marker`、`LICENSE`、`THIRD_PARTY_NOTICES.md`、`web/`、离线 KaTeX 字体与全部 DLL，不含任何 `data/` 或模型权重）。
2. `dist\LectureDesk-<version>-windows-x64-portable.zip`：Windows x64 便携版压缩包。
3. `dist\LectureDesk-<version>-windows-x64-setup.exe`（若本机已安装 Inno Setup 6）：普通用户免管理员安装程序，写入 `installed.marker`，默认数据目录为 `%LOCALAPPDATA%\LectureDesk\data`，升级不会覆盖已有笔记与模型。
4. `dist/SHA256SUMS.txt` 记录本次构建的哈希。工作流另行添加应用源码 ZIP 的哈希。
5. `LectureDesk-<version>-third-party-corresponding-source.zip` 及 `LectureDesk-<version>-windows-x64-audit.json` 必须与二进制一起保存。单独复编媒体栈见 [MEDIA_BUILD.md](../packaging/MEDIA_BUILD.md)。

在干净目录中构建。构建环境若可导入预编译 av 将立即停止。首次运行下载并验证 FFmpeg、签名、公钥、PyAV 源码、LLVM-MinGW 和 MSYS make，缓存到 `build/media/`。仅测试环境需要编码器。单独复核时保持 `dist/LectureDesk` 原样，不在其中启动程序。

升级时审阅 `windows-inventory.json` 中的每个变动，检查来源、许可和 DLL 导入。重新验证归档配置、二进制哈希及完整文件名集合后才可更新 `audit_windows.py` 的锁定值。任何差异均中止构建，禁止直接用失败产物自动刷新清单。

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
