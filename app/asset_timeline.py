"""把 SRT、WebVTT、本地语音和外部模型统一转换成原片毫秒轴上的可审核分段建议。"""

import json
import math
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from .asset_ai import provider, safe_text
from .asset_config import asr_backend
from .asset_media import run_codec, transcode
from .asset_search import seconds
from .asset_store import check_safe

TIMESTAMP = re.compile(r"(?:(\d{1,2}):)?([0-5]\d):([0-5]\d)[,.](\d{3})")
WINDOW_MS = 600_000


@dataclass(frozen=True)
class Cue:
    """表示以原片为基准的半开时间区间及已验证文字，起止均为整数毫秒。"""

    start: int
    end: int
    text: str


def timecode(value: str) -> int:
    """解析 value（str 字幕时间），返回 int 毫秒，小时、分钟或毫秒格式不正确时抛 HTTPException。"""
    match = TIMESTAMP.fullmatch(value)
    if not match:
        raise HTTPException(422, "字幕时间应为 HH:MM:SS,mmm 或 MM:SS.mmm")
    hours, minutes, secs, ms = [int(piece or "0") for piece in match.groups()]
    return ((hours * 60 + minutes) * 60 + secs) * 1000 + ms


def read_captions(content: str, duration: int) -> list[Cue]:
    """读取 content（str 字幕）并校验 duration（int 原片毫秒数），返回 list[Cue]，无效、越界或不安全时抛 HTTPException。"""
    data = content.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    blocks = re.split(r"\n[ \t]*\n+", data)
    if blocks and blocks[0].split("\n")[0].strip() == "WEBVTT":
        blocks = blocks[1:]
    cues = []
    for number, block in enumerate(blocks, 1):
        lines = [line.strip() for line in block.splitlines()]
        if "-->" not in lines[0]:
            lines = lines[1:]
        if len(lines) < 2 or lines[0].count("-->") != 1 or any("-->" in line for line in lines[1:]):
            raise HTTPException(422, f"第 {number} 条字幕缺少时间、正文或空行分隔")
        begin, end = (piece.strip() for piece in lines[0].split("-->"))
        start_ms, end_ms = timecode(begin), timecode(end.split(" ", 1)[0])
        text = " ".join(lines[1:]).strip()
        if not text or "<" in text or ">" in text:
            raise HTTPException(422, f"第 {number} 条字幕应为纯文本")
        check_safe(text)
        if (cues and start_ms < cues[-1].end) or not start_ms < end_ms <= duration:
            raise HTTPException(422, f"第 {number} 条字幕重叠、逆序或超出原片时长")
        cues.append(Cue(start_ms, end_ms, text))
    if not cues:
        raise HTTPException(422, "字幕中没有有效时间段")
    return cues


def vosk_segments(media: bytes, start: int, end: int) -> list[dict]:
    """从 media（bytes 原片）的 start、end（int 毫秒）窗口提取 PCM，返回 list[dict] 相对语句时间，失败抛 HTTPException 或 OSError。"""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "source"
        path.write_bytes(media)
        pcm = run_codec(["ffmpeg", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                         "-format_whitelist", "mov,matroska,webm", "-ss", f"{start / 1000:.3f}", "-i", str(path),
                         "-t", f"{(end - start) / 1000:.3f}", "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
                         "-f", "s16le", "pipe:1"], 60)
    if not pcm:
        raise HTTPException(422, "没有可解码的音轨，请提供字幕或检查音频")
    try:
        output = subprocess.run(
            [os.environ["ASSET_VOSK_PYTHON"], "-I", str(Path(__file__).with_name("asset_speech.py")),
             os.environ["ASSET_VOSK_MODEL"]],
            # 本机 CPU 可能慢于实时。给每个窗口有限的处理预算，绝不无限等待推理进程。
            input=pcm, capture_output=True, timeout=min(420, 45 + (end - start) // 500), check=True,
            env={"PATH": os.getenv("PATH", ""), "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "2"},
        )
        return json.loads(output.stdout)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Vosk 识别超时，请提供带时间戳字幕") from None
    except (subprocess.SubprocessError, OSError, ValueError, KeyError):
        raise HTTPException(503, "Vosk 启动或识别失败，请检查独立环境和本地权重") from None


def timed_cues(rows: list[dict], offset: int, length: int) -> list[Cue]:
    """把 rows（list[dict] 语音秒数）校验并平移 offset（int 毫秒），限定 length（int 窗长），返回 list[Cue]，时间无效抛 HTTPException。"""
    cues = []
    previous = 0
    try:
        if not isinstance(rows, list) or len(rows) > 5000:
            raise ValueError
        for row in rows:
            times = (row["start"], row["end"])
            if any(type(t) not in (float, int) or not 0 <= t <= length / 1000 + 0.05 or not math.isfinite(t)
                   for t in times) or not isinstance(row["text"], str):
                raise ValueError
            start, end = [round(t * 1000) for t in times]
            # 音频封装尾帧可多出几十毫秒，授权句段永远不允许越过实际原片边界。
            end = min(end, length)
            if start < previous or end <= start:
                raise ValueError
            previous = end
            text = safe_text(row["text"])
            if text:
                cues.append(Cue(start + offset, end + offset, text))
    except (KeyError, TypeError, ValueError, OverflowError):
        raise HTTPException(502, "语音服务未提供有效的顺序时间戳，请启用分段输出或导入字幕") from None
    return cues


def transcribe(media: bytes, start: int, end: int, *, timed: bool = True) -> list[Cue]:
    """识别 media（bytes 原片）中 start 到 end（int 毫秒），timed（bool）要求逐句时间，返回 list[Cue]，模型、音轨或协议错误抛 HTTPException。"""
    backend = asr_backend()
    cues = []
    # 控制解码峰值，长片分窗发送。每个窗口都从本地净化原片按绝对位置截取，不累加编码时长。
    window_ms = 180_000 if backend == "vosk" else WINDOW_MS
    for position in range(start, end, window_ms):
        stop = min(end, position + window_ms)
        if backend == "vosk":
            rows = vosk_segments(media, position, stop)
        else:
            audio = transcode(media, position, stop, audio=True)
            form = {"model": os.getenv("ASSET_ASR_MODEL", "whisper-1"), "response_format": "json"}
            if timed:
                form.update({"response_format": "verbose_json", "timestamp_granularities[]": "segment"})
            result = provider("/audio/transcriptions", files={"file": ("audio.mp3", audio, "audio/mpeg")}, data=form)
            rows = result.get("segments") if timed else [
                {"start": 0, "end": (stop - position) / 1000, "text": result.get("text")}]
        cues.extend(timed_cues(rows, position, stop - position))
        if len(cues) > 20000:
            raise HTTPException(413, "语音时间轴过长，请按章节拆开上传")
    if not cues:
        raise HTTPException(422, "未识别到安全的语音内容，请检查音轨或导入字幕")
    return cues


def suggestions(cues: list[Cue], target_sec: int) -> list[dict]:
    """按停顿与 target_sec（int 目标秒）组合 cues（list[Cue]），返回 list[dict] 待确认片段，超出条数或问题长度抛 HTTPException。"""
    groups: list[list[Cue]] = []
    for cue in cues:
        # 不能为满足目标时长切断一句话，也不能把长静默和无字幕画面拼进同一授权区间。
        if (not groups or cue.end - groups[-1][0].start > target_sec * 1000
                or cue.start - groups[-1][-1].end >= 5000):
            groups.append([])
        groups[-1].append(cue)
    if not groups or len(groups) > 32:
        raise HTTPException(422, "未形成可用分段或超过 32 段，请调整目标时长或拆分原片")
    result = []
    for group in groups:
        text = "。".join(cue.text.rstrip("。") for cue in group).strip("。 ")
        if not text or len(text) > 2000:
            raise HTTPException(422, "分段检索文本应为 1 至 2000 字，请缩短目标时长或修订字幕")
        check_safe(text)
        result.append({"start_sec": seconds(group[0].start), "end_sec": seconds(group[-1].end),
                       "title": text[:80], "retrieval_text": text})
    return result
