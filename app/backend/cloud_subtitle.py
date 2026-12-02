# -*- coding: utf-8 -*-
"""云端语音转字幕（安卓版）。

桌面版的 faster-whisper 依赖 ctranslate2，没有 Android wheel，
所以安卓端改成调用 OpenAI 兼容的云端 ASR 接口，API Key 由用户在设置里填。
支持 OpenAI Whisper API / 硅基流动 SenseVoice / 任何兼容 /audio/transcriptions 的服务。
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_ENDPOINT = "https://api.openai.com/v1/audio/transcriptions"
DEFAULT_MODEL = "whisper-1"

PROVIDERS = {
    "openai": ("OpenAI Whisper", "https://api.openai.com/v1/audio/transcriptions", "whisper-1"),
    "siliconflow": ("硅基流动 SenseVoice", "https://api.siliconflow.cn/v1/audio/transcriptions", "FunAudioLLM/SenseVoiceSmall"),
    "custom": ("自定义兼容接口", "", ""),
}


def provider_info(name):
    return PROVIDERS.get(name, PROVIDERS["openai"])


def transcribe_file(audio_path, settings):
    """把音频文件送云端识别，返回 SRT 文本。

    settings 需要的键：
      cloud_asr_provider  openai / siliconflow / custom
      cloud_asr_endpoint  自定义接口地址（provider=custom 时必填）
      cloud_asr_model     模型名
      cloud_asr_key       API Key
      cloud_asr_lang      提示语言，如 zh / en
    """
    audio = Path(audio_path)
    if not audio.is_file():
        raise RuntimeError("音频文件不存在：" + str(audio))

    provider = str(settings.get("cloud_asr_provider") or "openai").strip().lower()
    _, default_endpoint, default_model = provider_info(provider)
    endpoint = str(settings.get("cloud_asr_endpoint") or default_endpoint or "").strip()
    model = str(settings.get("cloud_asr_model") or default_model or "").strip()
    key = str(settings.get("cloud_asr_key") or "").strip()
    lang = str(settings.get("cloud_asr_lang") or "zh").strip()

    if not endpoint:
        raise RuntimeError("请先填写云端识别接口地址")
    if not key:
        raise RuntimeError("请先填写 API Key")
    if not model:
        raise RuntimeError("请先填写模型名")

    boundary = "----NandengASRBoundary"
    fields = [("model", model), ("language", lang), ("response_format", "verbose_json")]
    body = bytearray()
    for name, value in fields:
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        body += value.encode("utf-8") + b"\r\n"
    body += f"--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="file"; filename="audio.m4a"\r\n'
    body += b"Content-Type: application/octet-stream\r\n\r\n"
    body += audio.read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        endpoint,
        data=bytes(body),
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "NandengPlayer-Android/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"云端识别失败（HTTP {exc.code}）：{detail}")
    except Exception as exc:
        raise RuntimeError("云端识别失败：" + str(exc))

    try:
        data = json.loads(raw)
    except ValueError:
        raise RuntimeError("云端返回了无法解析的内容")

    segments = data.get("segments") or []
    if not segments:
        text = str(data.get("text") or "").strip()
        if not text:
            raise RuntimeError("云端没有返回任何字幕内容")
        return "1\n00:00:00,000 --> 00:00:05,000\n" + text + "\n\n"

    lines = []
    for idx, seg in enumerate(segments, 1):
        start = _fmt_time(seg.get("start", 0))
        end = _fmt_time(seg.get("end", 0))
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        lines.append(f"{idx}\n{start} --> {end}\n{text}\n")
    return "\n".join(lines)


def _fmt_time(seconds):
    try:
        total = max(0.0, float(seconds))
    except (TypeError, ValueError):
        total = 0.0
    hours = int(total // 3600)
    minutes = int((total % 3600) // 60)
    secs = int(total % 60)
    millis = int((total - int(total)) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"
