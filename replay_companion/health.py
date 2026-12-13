"""Per-engine recording health checks with conservative, debounced alerts."""
from datetime import datetime
import math
import time


MESSAGES = {
    "video_stalled": ("视频进度长时间未变化，请检查播放或缓冲状态", "warning"),
    "video_frozen": ("视频进度在走，但播放器长时间未输出新帧，请检查画面", "warning"),
    "network_buffering": ("视频持续缓冲，请检查网络连接", "warning"),
    "audio_silent": ("持续未检测到课堂声音：可能是老师上课未使用麦克风（原视频无声），也请检查网页是否静音或音频设备选择。", "warning"),
    "black_screen": ("画面持续接近全黑，请检查课程窗口或截图区域", "warning"),
    "player_missing": ("课程播放器暂不可用；标签页可能已关闭或课程页未加载", "error"),
    "login_expired": ("课程页可能已退出登录，请重新选择并打开课程页面", "error"),
    "audio_device": ("音频设备已断开或录音失败", "error"),
    "screenshot_failed": ("截图持续失败，请检查窗口、权限和磁盘空间", "error"),
    "disk_low": ("磁盘空间偏低，请尽快清理可清理缓存", "warning"),
    "disk_critical": ("磁盘空间不足，录制已安全停止", "error"),
    "storage_write": ("任务状态保存失败，请检查磁盘空间和文件权限", "error"),
    "monitor_failure": ("录制健康监控失败，录制已安全停止", "error"),
}


DEFAULT_THRESHOLDS = {
    "video_stall_seconds": 45,
    "frame_freeze_seconds": 45,
    "screenshot_timeout_seconds": 15,
    "network_buffer_seconds": 25,
    "audio_silence_seconds": 16,
    "black_screen_seconds": 20,
    "player_missing_seconds": 8,
    "confirmations": 3,
    "cooldown_seconds": 120,
}


class HealthMonitor:
    def __init__(self, thresholds=None):
        thresholds = thresholds or {}
        unknown = set(thresholds) - set(DEFAULT_THRESHOLDS)
        if unknown:
            raise ValueError("未知健康阈值: " + ", ".join(sorted(unknown)))
        self.thresholds = {**DEFAULT_THRESHOLDS, **thresholds}
        for key, value in self.thresholds.items():
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0):
                raise ValueError(f"健康阈值必须是正数: {key}")
        if type(self.thresholds["confirmations"]) is not int:
            raise ValueError("confirmations 必须是正整数")
        self.reset()

    def reset(self):
        self._conditions = {}
        self._observed_since = {}
        self._active = {}
        self._last_alert = {}
        self._decoded = self._decoded_at = self._decoded_time = None
        self._last_video_time = None
        self._video_progress_at = None
        self._audio_at = None
        self._bright_at = None

    def update(self, sample, now=None):
        now = time.monotonic() if now is None else now
        browser = sample.get("source") == "browser"
        paused = bool(sample.get("paused"))
        player_state = sample.get("player_state", "ready")
        video_time = sample.get("video_time")

        buffering = browser and not paused and bool(sample.get("buffering"))
        playing = browser and not paused and player_state == "ready" and not buffering
        if playing and isinstance(video_time, (int, float)):
            if self._last_video_time is None or abs(video_time - self._last_video_time) >= 0.2:
                self._video_progress_at = now
                self._last_video_time = video_time
            elif self._video_progress_at is None:
                self._video_progress_at = now
        else:
            self._video_progress_at = now
            self._last_video_time = None

        # A static slide can produce thousands of identical decoded frames.
        decoded = sample.get("decoded_frames")
        frozen = False
        if not playing or not decoded or video_time is None:
            self._decoded = None
        elif decoded != self._decoded:
            self._decoded, self._decoded_at, self._decoded_time = decoded, now, video_time
        else:
            frozen = (now - self._decoded_at >= self.thresholds["frame_freeze_seconds"]
                      and video_time > self._decoded_time + .2 and self._video_progress_at == now)

        level = sample.get("audio_level", 0) or 0
        if browser and paused:
            self._audio_at = now
        elif level > 0.005:
            self._audio_at = now
        elif self._audio_at is None:
            self._audio_at = now

        brightness = sample.get("brightness")
        if brightness is None or brightness > 3.0 or (browser and paused):
            self._bright_at = now
        elif self._bright_at is None:
            self._bright_at = now

        player_missing = player_state == "missing"
        login_expired = player_state == "login"
        for code, observed in (("player_missing", player_missing), ("login_expired", login_expired),
                               ("network_buffering", buffering)):
            if observed:
                self._observed_since.setdefault(code, now)
            else:
                self._observed_since.pop(code, None)
        conditions = {
            "video_frozen": frozen,
            "video_stalled": (playing
                              and self._video_progress_at is not None
                              and now - self._video_progress_at >= self.thresholds["video_stall_seconds"]),
            "network_buffering": (buffering and now - self._observed_since["network_buffering"]
                                  >= self.thresholds["network_buffer_seconds"]),
            "audio_silent": (not (browser and paused) and self._audio_at is not None
                             and now - self._audio_at >= self.thresholds["audio_silence_seconds"]),
            "black_screen": (not (browser and paused) and self._bright_at is not None
                             and now - self._bright_at >= self.thresholds["black_screen_seconds"]),
            "player_missing": (player_missing and now - self._observed_since["player_missing"]
                               >= self.thresholds["player_missing_seconds"])
                              or sample.get("error_kind") == "player_missing",
            "login_expired": (login_expired and now - self._observed_since["login_expired"]
                              >= self.thresholds["player_missing_seconds"])
                             or sample.get("error_kind") == "login_expired",
            "audio_device": sample.get("error_kind") == "audio_device",
            "screenshot_failed": (sample.get("error_kind") == "screenshot" or
                                  (not paused and player_state == "ready" and
                                   sample.get("frame_age", 0) >= self.thresholds["screenshot_timeout_seconds"])),
            "disk_low": sample.get("disk_state") == "low",
            "disk_critical": sample.get("disk_state") == "critical",
            "storage_write": sample.get("error_kind") == "storage_write",
            "monitor_failure": sample.get("error_kind") == "monitor_failure",
        }
        events = []
        for code, active in conditions.items():
            if active:
                state = self._conditions.setdefault(code, {"since": now, "count": 0})
                state["count"] += 1
                terminal_error = sample.get("terminal_error") and code in {
                    "player_missing", "login_expired", "audio_device", "screenshot_failed",
                    "disk_critical", "storage_write", "monitor_failure"}
                if state["count"] < self.thresholds["confirmations"] and not terminal_error:
                    continue
                if code not in self._active:
                    title, severity = MESSAGES[code]
                    alert = dict(code=code, message=title, severity=severity,
                                 since=datetime.now().astimezone().isoformat())
                    self._active[code] = alert
                    if now - self._last_alert.get(code, -1e12) >= self.thresholds["cooldown_seconds"]:
                        events.append(dict(kind="alert", **alert))
                        self._last_alert[code] = now
            else:
                self._conditions.pop(code, None)
                alert = self._active.pop(code, None)
                if alert:
                    events.append(dict(kind="recovered", code=code,
                                       message="已恢复：" + alert["message"], severity="info"))

        alerts = sorted(self._active.values(), key=lambda item: (item["severity"] != "error", item["code"]))
        return dict(state="error" if any(a["severity"] == "error" for a in alerts)
                    else "warning" if alerts else "healthy", alerts=alerts, events=events)
