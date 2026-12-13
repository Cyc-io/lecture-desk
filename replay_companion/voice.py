"""Local checks for extracted 16-bit PCM and sparse SenseVoice output."""
import re
import wave

VOICE_WARNING = (
    "检测到该课程几乎没有有效人声（常见原因：老师上课未使用/未开启麦克风，导致原录播无声）。"
    "建议切换「完整图文模式」或使用「提取课件 PDF」整理 PPT/板书，也可上传老师原课件辅助生成笔记。"
)


def quiet_pcm(path):
    """Use bounded blocks. A single non-quiet block preserves the segment for ASR."""
    import numpy as np

    with wave.open(str(path), "rb") as audio:
        if audio.getsampwidth() != 2:
            return False
        while block := audio.readframes(16000):
            samples = np.frombuffer(block, dtype="<i2").astype(np.float32)
            if np.max(np.abs(samples)) > 160 or np.mean(samples * samples) > 32 ** 2:
                return False
    return True


def useful_text(text):
    body = re.sub(r"^\s*\[[\d.:]+s?\]", "", str(text))
    body = re.sub(r"[\W_]", "", body)
    return "" if re.fullmatch(r"[我嗯啊哦呃唔哎诶噢]+", body) else body


def sparse_speech(lines, seconds):
    if seconds <= 60:
        return False
    count = sum(len(useful_text(line.get("text", "") if isinstance(line, dict) else line)) for line in lines)
    return count < min(100, max(10, seconds / 60))
