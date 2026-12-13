import queue
import sys
import threading
import time
import wave


def open_exclusive_media(directory, prefix, stamp_ms, suffix):
    """Create a uniquely timestamped media file exclusively without overwriting."""
    base_ms = max(0, int(stamp_ms))
    for delta in range(1000):
        path = directory / f"{prefix}-{base_ms + delta:012}{suffix}"
        try:
            return path, path.open("xb")
        except FileExistsError:
            continue
    raise FileExistsError(f"无法为 {prefix}-{base_ms:012}{suffix} 分配唯一文件名")


class Board:
    """Keep the sharpest stable view. Ignore brief overlays and loss of detail."""
    def __init__(self):
        self.previous = self.saved = self.best = None
        self.score = self.count = 0

    def sample(self, image, elapsed):
        import cv2

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        thumb = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
        sharpness = cv2.Laplacian(gray, cv2.CV_32F).var()
        changed = self.previous is None or self.diff(thumb, self.previous) > 0.025
        self.previous = thumb
        if changed or self.count >= 5 or sharpness < 6 or thumb.std() < 5:
            self.count = self.score = 0
            self.best = None
        if sharpness < 6 or thumb.std() < 5:
            return
        self.count += 1
        if sharpness > self.score:
            self.best = (elapsed, image, thumb)
            self.score = sharpness
        if self.count < 3:
            return
        stamp, frame, candidate = self.best
        if self.saved is not None:
            difference = self.diff(candidate, self.saved)
            if difference < 0.006 or (difference < 0.35 and self.score < self.saved_score * 0.55):
                return
        self.saved, self.saved_score = candidate, self.score
        return stamp, frame

    @staticmethod
    def diff(a, b):
        import cv2
        import numpy as np

        return np.mean(cv2.absdiff(a, b) > 25)


class Capture:
    def __init__(self, directory, region, elapsed_offset=0, board_count=0):
        self.directory, self.region = directory, region
        self.stop = threading.Event()
        self.ready = [threading.Event(), threading.Event()]
        self.error = self.error_kind = None
        self.level = 0
        self.board_count = board_count
        self.last_audio_at = None
        self.last_frame_brightness = None
        self.last_frame_at = None
        self.elapsed_offset = max(0, float(elapsed_offset))
        self.power_lease = False
        self.speed = 1
        self.started = time.monotonic()
        self.threads = [threading.Thread(target=self.run, args=(i, fn), daemon=True)
                        for i, fn in enumerate((self.audio, self.video))]

    def cancel(self):
        self.stop.set()

    def sample(self, board, frame):
        import cv2
        import numpy as np

        self.last_frame_at = time.monotonic()
        self.last_frame_brightness = float(np.mean(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)))
        result = board.sample(frame, self.elapsed())
        if result:
            stamp, best = result
            _, output = open_exclusive_media(self.directory, "board", int(stamp * 1000), ".jpg")
            with output:
                output.write(cv2.imencode(".jpg", best, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes())
            self.board_count += 1

    def restore_board(self, board):
        import cv2

        for path in sorted(self.directory.glob("board-*.jpg"), reverse=True):
            gray = read_board(path, cv2.IMREAD_GRAYSCALE)
            if gray is not None:
                board.saved = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
                board.saved_score = cv2.Laplacian(gray, cv2.CV_32F).var()
                return

    def elapsed(self):
        return round(self.elapsed_offset + time.monotonic() - self.started, 2)

    def run(self, i, fn):
        try:
            if i == 0 and getattr(self, "preserve_on_failed_start", False):
                # Never record audio from the wrong playback point during a seek.
                while not self.ready[1].wait(.1):
                    if self.stop.is_set():
                        return
                if self.stop.is_set():
                    return
            fn()
        except Exception:
            self.error = ("系统环回录音失败，请检查 Windows 默认播放设备", "截图失败，请重新框选录制区域")[i]
            self.error_kind = ("audio_device", "screenshot")[i]
            self.stop.set()
        finally:
            self.ready[i].set()

    def audio(self):
        import numpy as np

        import pyaudiowpatch as pa

        with pa.PyAudio() as audio:
            device = audio.get_default_wasapi_loopback()
            rate, channels = int(device["defaultSampleRate"]), int(device["maxInputChannels"])
            chunks = queue.Queue(maxsize=256)

            # WASAPI may deliver no buffers while playback is paused. Never
            # block shutdown on a synchronous read from a silent device.
            def receive(data, frame_count, timing, flags):
                try:
                    chunks.put_nowait((self.elapsed(), data))
                except queue.Full:
                    return None, pa.paAbort
                return None, pa.paContinue

            stream = audio.open(format=pa.paInt16, channels=channels, rate=rate, input=True,
                                input_device_index=int(device["index"]), frames_per_buffer=2048,
                                stream_callback=receive)
            try:
                self.ready[0].set()
                # Start a fresh timestamped segment after a silent device gap.
                limit = min(rate * 120, 10_000_000)
                while not self.stop.is_set():
                    try:
                        stamp, data = chunks.get(timeout=.2)
                    except queue.Empty:
                        self.level = 0
                        if not stream.is_active():
                            raise OSError("loopback disconnected")
                        continue
                    start = max(self.elapsed_offset, stamp - len(data) / (2 * channels * rate))
                    _, raw = open_exclusive_media(self.directory, "audio", int(start * 1000), ".wav")
                    with raw, wave.open(raw, "wb") as out:
                        out.setparams((1, 2, rate, 0, "NONE", "NONE"))
                        while True:
                            samples = np.frombuffer(data, dtype=np.int16).reshape(-1, channels)
                            mono = samples.mean(axis=1)
                            self.level = round(min(1, np.sqrt(np.mean(mono ** 2)) / 8192), 3)
                            self.last_audio_at = time.monotonic()
                            out.writeframes(mono.astype(np.int16).tobytes())
                            if self.stop.is_set() or out.tell() >= limit:
                                break
                            try:
                                _, data = chunks.get(timeout=.2)
                            except queue.Empty:
                                self.level = 0
                                break
            finally:
                stream.close()

    def video(self):
        import cv2
        import numpy as np

        import mss

        if sys.platform == "win32":
            import ctypes
            if hasattr(ctypes.windll.user32, "SetThreadDpiAwarenessContext"):
                ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        box = dict(zip(("left", "top", "width", "height"), self.region))
        board = Board()
        self.restore_board(board)
        with mss.mss() as screen:
            while not self.stop.is_set():
                frame = cv2.cvtColor(np.asarray(screen.grab(box)), cv2.COLOR_BGRA2BGR)
                self.sample(board, frame)
                self.ready[1].set()
                self.stop.wait(1 / self.speed)


def read_board(path, mode=None):
    import cv2
    import numpy as np

    if mode is None:
        mode = cv2.IMREAD_COLOR
    try:
        raw = path.read_bytes()
        if raw:
            return cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), mode)
    except (OSError, cv2.error):
        pass
    return None
