"""Generate offline fixtures and printable samples without reading user data."""

import base64
import json
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from replay_companion.exporters import export_docx, export_markdown_course, export_pdf
from replay_companion.library import Library

SID = "abcd1234" + "0" * 24
COURSE = "概率论与数理统计"
REPORT = r"""## 条件概率与独立性

已知事件 B 发生时，样本空间缩小到 B。计算条件概率时，分子和分母都要在同一个样本空间内计数。

$$P(A|B)=\frac{P(A\cap B)}{P(B)}$$

### 例题　不放回抽球

袋中有 3 个蓝球、2 个白球。第一次抽到蓝球后，第二次抽到蓝球的概率是多少？

- 剩下 4 个球，其中 2 个蓝球、2 个白球。
- 第二次抽到蓝球的概率为 $\frac{2}{4}=\frac{1}{2}$。

| 抽取方式 | 第二次抽到蓝球的概率 | 两次结果 |
| --- | --- | --- |
| 放回 | 3/5 | 独立 |
| 不放回 | 1/2 | 不独立 |

### 课后练习

1. 如果第一次抽到白球，第二次抽到蓝球的概率如何变化？
2. 改为放回抽样，计算连续两次都抽到蓝球的概率。
"""


def fixture(root, sid=SID, course=COURSE, report=REPORT):
    folder = root / sid
    folder.mkdir(parents=True)
    slide = Image.new("RGB", (1120, 380), "#f0f5fa")
    draw = ImageDraw.Draw(slide)
    font = ImageFont.truetype("msyh.ttc", 36) if Path("C:/Windows/Fonts/msyh.ttc").is_file() else None
    for x, total, blue, label in [(50, 5, 3, "抽取前"), (645, 4, 2, "抽走一个蓝球后")]:
        draw.text((x, 48), label if font else str(total), font=font, fill="#18394c")
        draw.text((x, 275), f"{blue} / {total}", font=font, fill="#18394c")
        for i in range(total):
            left = x + 90 * i
            draw.ellipse((left, 150, left+68, 218), fill="#1b72b4" if i < blue else "white",
                         outline="#1b72b4", width=4)
    draw.line((540, 184, 603, 184), fill="#277c75", width=6)
    draw.polygon([(622, 184), (600, 170), (600, 198)], fill="#277c75")
    board = folder / "board-0000075000.jpg"
    slide.save(board, quality=95)
    meta = dict(course=course, sessionId=sid, createdAt="2026-09-16T09:00:00+08:00",
                duration=1800.5, teacher="林老师", semester="2026 秋季", source="screen",
                tags=["概率论"], apiKey="NEVER_INCLUDE_CONFIG")
    note = dict(report=report, warning="NEVER_INCLUDE_CONFIG", frames=[
        dict(timestampMs=75000, jpegBase64=base64.b64encode(board.read_bytes()).decode())
    ], transcript=["[75.00s] 请比较图中两组球的数量，注意第二次抽取时分母变成了四。",
                   "[92.50s] 如果把第一个球放回去，第二次抽到蓝球的概率就和第一次一样。"])
    for name, data in (("session", meta), ("note", note), ("transcript", note["transcript"])):
        (folder / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    return folder


def generate(destination):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "模拟课程"
        fixture(root)
        library = Library(root)
        assert library.scan()["indexed"] == 1
        for exporter in (export_docx, export_pdf):
            print(exporter(library, SID, destination))
        print(export_markdown_course(library, COURSE, destination, zip_bundle=True))


if __name__ == "__main__":
    import sys
    generate(Path(sys.argv[1]))
