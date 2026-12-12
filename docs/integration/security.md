# 安全与本地运行能力集成说明

本文记录 `replay_companion/security/`、`downloads/` 和 `diagnostics/` 中可复用的本地接口。当前实现是独立能力模块，尚未接入应用现有 API、ASR/OCR 工作流或前端；集成时请按本文列出的触点改动，并保持密钥只在本地后端解封装。

## API Key 安全存储

`ApiKeyStore` 默认用 Windows 当前用户范围的 DPAPI (`CryptProtectData` / `CryptUnprotectData`) 保护 API Key。配置 JSON 仅含 Base64 编码的密文 `apiKeyEncrypted` 和绑定地址 `apiKeyEndpoint`，不保存明文。`WindowsDPAPI` 在非 Windows 系统显式抛出 `UnsupportedPlatformError`，不会回退到明文或自制静态密钥。测试中注入的假 DPAPI 仅用于模拟，不能用于生产。

```python
from pathlib import Path

from replay_companion.security import ApiKeyStore, EndpointMismatchError

store = ApiKeyStore(Path(data_dir) / "config.json")
status = store.public_status(current_api_url)
# 只将 hasKey/protected/endpointMatches/needsMigration/reason 等状态返回前端。
if status["needsMigration"]:
    store.migrate_legacy_config(endpoint=current_api_url)

try:
    provider_key = store.read(endpoint=current_api_url)
except EndpointMismatchError:
    # 要求用户确认地址并重新输入密钥；不得自动复用旧密钥。
    raise
```

公开方法：`status(endpoint=None)` / `public_status(endpoint=None)`、`has_key()`、`save(key, endpoint=None)`、`read(endpoint=None)`、`migrate_legacy_config(endpoint=None)`、`delete()`。`KeyStatus.to_public_dict()` 不含密钥。地址只做空白和末尾斜杠规范化；不同地址会失败关闭。API 地址变化时，必须由用户明确输入并保存新密钥，不能把解密结果发往新地址。不要把 `read()` 的返回值写入日志、诊断数据、网页响应或配置文件。

### 旧配置迁移

默认兼容旧字段 `apiKey` 和现有地址字段 `baseURL`，也可在构造时显式指定旧字段名。迁移先加密、再用 DPAPI 解密验证相同字节，随后在同目录创建临时 JSON、写入并 `fsync`，最后用 `os.replace` 原子替换配置；只有替换成功后旧明文字段才从新配置中移除。发生加密、验证或原子替换错误时，旧配置保持可恢复，不得删除手工备份或尝试写入明文回退。迁移由应用在用户确认后调用，而不是由读取状态接口隐式触发。

DPAPI 保护针对当前 Windows 用户，不是抵御该用户权限下的恶意进程、调试器或已失陷应用的安全边界；应用使用密钥时必须在进程内解密。配置文件其余内容仍按本地文件权限保护。

## 模型下载管理器

只为经过项目维护者确认的模型清单建立 `DownloadSpec`；必须提供 64 位 SHA-256、明确 HTTPS URL 和可信主机白名单。不要接受用户任意 URL 或带凭据/查询参数的初始下载 URL。

```python
from pathlib import Path

from replay_companion.downloads import DownloadControl, DownloadSpec, ModelDownloader

spec = DownloadSpec(
    name="model.onnx",
    destination=Path(model_cache) / "model.onnx",
    sources=("https://models.example.org/catalog/model.onnx",),
    sha256=MODEL_CATALOG_SHA256,  # 来自随应用发布的可信清单，恰为 64 位十六进制值
    expected_size=MODEL_CATALOG_SIZE,
    trusted_hosts=("models.example.org",),
)
control = DownloadControl()
result = ModelDownloader(retries=2).download(spec, progress=on_progress, control=control)
# result.path / result.size / result.sha256 / result.source_host
```

`ModelDownloader.download(spec, progress=None, control=None)` 是同步调用，UI 集成应放入工作线程。`DownloadProgress` 提供 `status`、已接收/总字节、百分比、平均速度、ETA、尝试次数及来源主机；不要把密钥或下载签名地址加入进度信息。`DownloadControl.pause()`、`resume()`、`cancel()` 可在线程间调用；暂停和取消在网络分块边界生效，当前阻塞读取最多受 HTTP 超时约束。多个 `sources` 按清单顺序尝试，重定向必须仍位于 `trusted_hosts` 中。

下载器使用同目录 `.part` 和校验器元数据续传，发送 `Range` / `If-Range`，检查 `200` 忽略 Range、`206 Content-Range`、`416` 完整断点等情况；以 HTTPS 验证器（强 ETag 或 Last-Modified）确认续传对象，检查配置大小上限、可用空间和 SHA-256 后才原子安装。缓存目标已存在且符合校验时直接复用，不发起网络请求。目标已存在但不符合本次清单时，默认不下载、不覆盖，保护旧模型；仅在用户明确确认更新时对该 `DownloadSpec` 设置 `replace_existing=True`。离线模型用 `import_file(source_path, spec)`，同样进行校验；源文件保留，既有目标默认不覆盖。下载失败保留可用断点，校验失败的断点会清理。

保持 SenseVoice 缓存兼容的集成方式是继续使用现有缓存目录和文件名，并用可信模型清单中的 SHA-256 / 大小验证。校验匹配的现有文件会被原样复用；不匹配时必须提示用户处理，禁止静默删除或重新下载覆盖。不要在集成初始化或升级代码中清空模型缓存。

## 环境诊断

```python
from pathlib import Path

from replay_companion.diagnostics import EnvironmentDoctor, ModelFile

report = EnvironmentDoctor(
    project_root=project_root,
    data_dir=Path(data_dir),
    cache_dir=Path(model_cache),
    model_files=[ModelFile("model.onnx", Path(model_cache) / "model.onnx",
                           sha256=MODEL_CATALOG_SHA256, expected_size=MODEL_CATALOG_SIZE)],
    mode="source",  # 打包程序传入 "frozen"；省略时自动识别 sys.frozen
).run()
```

结果顶层含 `schema_version`、`app_version`、`mode`、`overall`、`generated_at`、`os`、`python`、`node_npm`、`dependencies`、`browsers`、`audio`、`disk`、`hardware` 和 `findings`。`overall` 及每条 finding 的 `status` 为 `PASS`、`WARNING` 或 `ERROR`；finding 包含 `summary`、`details`，必要时含 `recommendation`。源码模式检查 Python 3.12 64 位、虚拟环境、项目依赖以及 Node/npm；打包模式不要求用户安装 Python/Node，也不检查打包进程序的 Python 包。Node/npm 只作为开发工具提示。可通过 `include_hardware=False` 关闭可选硬件信息。

诊断会读取系统版本、浏览器位置、默认音频设备名称、模型校验信息、目录权限和磁盘空间；不会安装软件、改变系统设置或下载模型。目录可写检查只在最近存在的父目录创建并清理临时文件。WASAPI/设备检查依赖 Windows 与 PyAudioWPatch。调用 `require_dependency(module_name, display_name)` 可在真实依赖导入失败时提供明确中文提示。

## 本地日志与诊断 ZIP

```python
from replay_companion.security import get_structured_logger
from replay_companion.diagnostics import DiagnosticReportExporter

logger = get_structured_logger("lecture-desk", log_dir, rotation="time",
                               when="midnight", backup_count=7, task_id=task_id)
logger.info("任务处理完成", extra={"details": {"duration_seconds": 12.3}})

archive_path = DiagnosticReportExporter().export(
    destination,
    app_version=app_version,
    environment=environment_report,
    dependencies={"httpx": "resolved-version"},
    diagnostics={"overall": environment_report["overall"],
                 "findings": environment_report["findings"]},
    log_dir=log_dir,
)
```

日志是 JSONL，支持大小或时间轮转、等级、任务 ID 和敏感字段过滤。过滤器覆盖常见密钥、认证头、Cookie、学生标识、签名 URL、本地路径、浏览器 DevTools 连接 ID、音视频/图片、模型请求和逐字稿字段；日志调用方仍须遵循最小化原则，不能传入原始课堂内容。

ZIP 是固定成员白名单：`report.json` 和指定日志目录顶层符合大小限制的 `*.jsonl` 日志，逐行重新脱敏后以临时文件原子替换写入。导出器不会递归收集文件，不读取配置原件或浏览器资料，也不打包模型、录音、PPT、图片或逐字稿。调用方应仅传入本诊断模块的结构化结果及依赖版本，不得把任意配置对象、请求正文或用户文件放进参数。

## 应用集成触点

- `replay_companion/provider.py`：替换对 `config.json` API Key 明文字段的读写；仅将 `public_status()` 返回前端，后端在请求时以当前已确认地址调用 `read()`；保存和迁移错误应明确展示，地址变化时要求重新输入。
- `replay_companion/asr.py` 及 OCR 模型加载模块：以固定缓存目录/文件名和经过审核的模型清单创建 `DownloadSpec`；先复用有效 SenseVoice 缓存；把下载放到工作线程，向任务 UI 转发进度、暂停/取消以及失败状态。模型源、哈希和大小必须随可信应用版本维护。
- `replay_companion/engine.py`：协调模型下载任务 ID、诊断调用、日志 task ID 和进度事件；不得把原始音频/课堂文本写入诊断日志。
- `replay_companion/__main__.py`：按需提供显式诊断与 ZIP 导出入口；只返回脱敏报告，不在启动时自动改系统设置、安装依赖或迁移密钥。
- `replay_companion/browser.py` 与 `web/`：提供密钥是否已配置、诊断状态和下载控制/进度 UI；不得传递密钥值、DPAPI 密文、浏览器凭据或调试连接标识。
- `start.bat`、`requirements.txt`、`pack.py`：当前实现无需改动。集成阶段若改变启动、依赖或打包清单，应另行评审并确保不会将 `data/`、日志、模型缓存或临时文件打入发布包。

上列文件属于应用公共集成触点，本能力变更本身未修改它们。自动化验证仅覆盖临时目录、模拟网络和模拟配置；除 Windows DPAPI 往返外，不代表真实模型源、设备驱动、WASAPI 或完整应用入口已验证。

## 依赖与许可

本实现没有新增第三方运行依赖；下载使用项目已声明的 `httpx`，其余代码使用 Python 标准库和 Windows 系统 DPAPI API。未添加 `requirements-security.txt`。集成或发行时继续随项目维护已解析依赖的许可证/NOTICE 清单，按实际安装版本核查上游许可与再分发条件；本模块未复制第三方实现代码。
