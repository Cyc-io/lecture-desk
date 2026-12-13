# 录制稳定性集成交接

## 范围

本分支基于 `db7461a17583c53066c855128fb80742f29a6e3c`，仅增加录制健康、恢复、电源请求、存储监控和通知能力。没有实现多课程并行、独立音轨、OCR 或音画对齐。`Engine` 的模块依赖均可通过构造参数注入。新模块不使用模块级可变单例。

## 模块接口

- `replay_companion.health.HealthMonitor(thresholds=None)`：`update(sample, now=None)` 返回 `state`、当前 `alerts` 和 `events`（`alert` / `recovered`）。`thresholds` 支持覆盖 `DEFAULT_THRESHOLDS`。异常需连续达到 `confirmations` 次，恢复后移除活动告警。浏览器暂停时排除视频停滞与静音。浏览器缓冲计时从缓冲状态首次观测开始，静态画面本身不作为冻结信号。
- `replay_companion.recovery.scan_recoveries(root)`：列出未完成会话的安全字段。`repair_wav(path)` 仅处理可识别 PCM，`repair_session_wavs(directory)` 返回各音轨修复结果与媒体时间轴末端。无法识别或无有效音频的文件保留在原处，不会被当成有效录音。
- `replay_companion.power.PowerManager`：录制开始时 `acquire()`，录制结束时对每个成功调用都执行一次 `release()`，即便 `acquire()` 返回 `False`（其布尔值表示系统请求是否可用，引用计数租约仍需释放）。同一 manager 可供多任务共享。`close()` 释放全部剩余引用。默认每个 `Engine` 自有 manager，未来任务协调器应显式注入共享实例，避免模块全局单例。
- `replay_companion.storage_monitor.StorageMonitor(data_root, notes_root, ...)`：`before_start()` 进行开录检查。`snapshot(elapsed=0)` 返回剩余空间、分类占用、写入速率、剩余时长和状态。`preview_cleanup()` 返回确认 token 与候选文件。`clear_preview(token)` 只清理本次预览中的模型/临时下载缓存。
- `replay_companion.notifications.NotificationManager(enabled=True)`：`emit(title, message, kind)` 尝试 Windows Toast，并把结果留在有界队列。`since(cursor)` 供前端轮询。关闭通知会同时停止原生通知与网页回退。

## HTTP 与状态接口

`POST /api/status` 增加：

- `health: {state, alerts}`、`storage: {freeBytes, categories, writeBytesPerSecond, estimatedSeconds, state, minimumStartBytes}`。
- `recoveries`：未完成录制的可恢复信息。不返回浏览器调试 URL。
- `notificationsEnabled`、`notificationMode`、`notificationEvents`。请求可带整数 `notificationCursor`，前端按返回事件 ID 继续轮询。

恢复动作：

- `POST /api/recovery-continue`，参数 `{sessionId, tabId}`：重新选择专用浏览器中的课程页。
- `POST /api/recovery-continue-screen`，参数 `{sessionId, region}`：重新选择原课程窗口/录制区域。
- `POST /api/recovery-notes`，参数 `{sessionId, baseURL, model, vision}`：保留现有素材并生成笔记。
- `POST /api/recovery-abandon`，参数 `{sessionId}`：仅标记放弃恢复，不删除任何素材。

其他动作：`POST /api/notifications {enabled}`、`POST /api/storage-preview`、`POST /api/storage-clear {token}`。缓存清理在录制或笔记生成时拒绝执行。

## 时间轴与恢复约束

- `session.json` 通过同目录临时文件、`fsync` 和 `os.replace` 原子更新，约每 15 秒检查点保存。字段包括课程、录制时长、视频进度、实际/请求倍速、打点、恢复次数及素材索引。保存时过滤 URL、Cookie、token 和 ticket 字段。
- 恢复偏移取已保存录制时长和可读音频/关键帧末端的较大值，并额外留 1 秒间隙。音频分段名和关键帧名使用恢复后的录制时间。重启后不复用旧浏览器调试连接，浏览器录制须重新选标签页。
- 两种录制方式恢复时都把最后一张有效关键帧设为差异基准，避免静态 PPT 在续录首帧重复入库。WAV 仅修复 PCM、校验帧对齐。无法安全恢复的文件保持原样且不会参与转写。
- 录制期间系统请求仅为 `PowerRequestSystemRequired`，不申请显示器常亮，也不改系统电源计划。进程退出时 Windows 会清理进程持有的请求句柄。正常退出另显式释放。

## 检测与异常边界

- 可在构造引擎时传入 `health_monitor=HealthMonitor({"audio_silence_seconds": 240, "confirmations": 3})`。其余参数见 `health.DEFAULT_THRESHOLDS`。一般告警连续确认，设备已断开、播放器重试耗尽、磁盘到停录线等终止事件即时处理。清除活动告警会生成 `recovered` 事件。
- 浏览器画面冻结要求播放时间前进且已观察到的解码帧数持续不变。播放器未提供帧计数时只能判断播放停滞、截图超时或黑屏。窗口模式没有播放器信息，无法仅凭静止画面区分暂停、静态 PPT 和视频冻结。登录失效依赖播放器消失并出现登录表单的页面信号，缓冲提示也不能确定网络故障原因。
- 正常停录写入 `stopped`，异常停录和进程中断保留 `recording` 以供恢复。正在录制或生成时不提供恢复操作。继续录制会重用原编号，新的媒体文件用排他模式创建。浏览器会先确认目标播放点，再开始音频采集。重新定位失败保留原检查点。若上次检查点处于播放中，按其后已写入的有效音频时长和当时倍速估算播放点，期间暂停、拖动或变速可能造成偏差。续录不自动发送资料，手动生成需再次确认发送目的地。
- 选择保留素材生成时，先结束待恢复状态。若生成失败，在课程目录中重试。无法解码的关键帧会跳过，只有可用的单声道 PCM16 进入转写。
- 空间检查每轮读取剩余字节，分类占用与写入速率约每 5 秒采样一次。清理时校验预览令牌、实际路径、文件身份、修改时间和大小，跳过已替换文件。模型缓存清理后下次转写会重新准备模型。
- Windows 通过系统自带的 Windows PowerShell 调用 WinRT Toast，无新增包依赖。标题和正文以 JSON 从标准输入传入并写入 XML 文本节点。通知设置不可读时同时保留网页提示，因此可能收到两处提示。网页轮询只保留最近 40 条事件。

## 集成提示

- 基线之后的 `codex/preview` 提交 `a272d8a` 在 `CDPClient.player` 增加了 `probe` 参数和 `self.selected`。合并时建议签名为 `player(self, speed, probe=False, *, resume_time=None)`，保留探测分支及选中上下文。不要整体替换共享文件。
- 每个录制任务独立持有健康监控、录制时间与检查点。协调器共享同一 `PowerManager`，退出时统一 `close()`。若多任务共用素材目录，统一在调度层排除所有活动编号、协调缓存清理和通知游标。本分支仍是单任务引擎。对接独立音轨时应扩展文件名识别与时间轴换算。
- 合并 `pack.py` 时保留两边新增白名单。合并其他线程的设置、模型目录和笔记索引改动时保留发送确认、恢复元数据和缓存保护。集成后重跑 `smoke.py` 和核心分支的 `audio_isolation_smoke.py`。

## 验证范围

- 离线 smoke 测试使用伪造的时钟、磁盘容量、音频和播放器状态。它不等同于 Windows 真实 Toast、WASAPI 设备热拔插、真实课堂页面登录失效或实际低磁盘环境验证。
- 在 Windows 本机用合成音频和图片运行子进程，写入打点后强制退出，再由新引擎恢复。验证原文件未变、音频新增一段、静态画面未重复保存、原打点仍在。另检查了 Windows 电源请求的创建与释放，未等待系统真实休眠。
- 独立的无头 Chrome 临时配置验证了未完成任务的三项操作入口、存储数据与网页提示。WinRT 通知只构造测试对象，未发送到桌面。未访问真实课程、账号、密钥、付费模型或用户录制目录。
