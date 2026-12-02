# -*- coding: utf-8 -*-
"""台词文档 -> SRT 字幕。

支持：
- .txt（自动尝试 UTF-8 / GBK）
- .docx（直接解析 Word XML，无需安装 Office）
- 文档里若本身带 `00:00:01,000 --> 00:00:04,000` 时间轴，则原样规整输出
"""

import re
from pathlib import Path
from xml.etree import ElementTree as ET
import zipfile

TIME_RE = re.compile(
    r"(\d{1,2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{3})"
)
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def read_document(path):
    """读取文本文档，返回原始字符串。"""
    path = Path(path)
    if path.suffix.lower() == ".docx":
        return _read_docx(path)
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别文档编码（已尝试 UTF-8 和 GBK）")


def _read_docx(path):
    """从 docx 的 word/document.xml 提取段落文字。"""
    try:
        with zipfile.ZipFile(path) as package:
            xml = package.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise ValueError("不是有效的 Word 文档（.docx）") from exc

    root = ET.fromstring(xml)
    lines = []
    for paragraph in root.iter(WORD_NS + "p"):
        text = "".join(node.text or "" for node in paragraph.iter(WORD_NS + "t")).strip()
        if text:
            lines.append(text)
    return "\n".join(lines)


def parse_lines(text):
    """拆成非空台词行。"""
    return [line.strip() for line in text.splitlines() if line.strip()]


def has_timestamps(lines):
    """判断文档里是否已经带时间轴。"""
    return any(TIME_RE.search(line) for line in lines)


def format_time(seconds):
    """秒 -> SRT 的 HH:MM:SS,mmm"""
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rest = divmod(total_ms, 3600000)
    minutes, rest = divmod(rest, 60000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _normalize_stamp(value):
    return value.replace(".", ",")


def build_srt(lines, start=0.0, duration=3.0, total_duration=None):
    """生成 SRT 文本。

    lines: 台词行列表
    start: 起始秒数
    duration: 每句秒数
    total_duration: 若给出，则忽略 duration，按视频总时长均分
    """
    if not lines:
        return ""

    # 文档自带时间轴：原样规整为 SRT 块
    if has_timestamps(lines):
        blocks = []
        index = 1
        i = 0
        while i < len(lines):
            match = TIME_RE.search(lines[i])
            if not match:
                i += 1
                continue
            begin = _normalize_stamp(match.group(1))
            end = _normalize_stamp(match.group(2))
            i += 1
            text_lines = []
            while i < len(lines) and not TIME_RE.search(lines[i]):
                text_lines.append(lines[i])
                i += 1
            blocks.append(
                f"{index}\n{begin} --> {end}\n" + "\n".join(text_lines)
            )
            index += 1
        return "\n\n".join(blocks) + "\n"

    # 纯台词：按固定时长或视频总时长均分
    each = duration
    if total_duration and total_duration > 0:
        each = total_duration / len(lines)

    blocks = []
    for index, line in enumerate(lines):
        begin = float(start) + index * each
        end = begin + each
        blocks.append(
            f"{index + 1}\n{format_time(begin)} --> {format_time(end)}\n{line}"
        )
    return "\n\n".join(blocks) + "\n"
