"""按内容识别上传、清除容器元数据、裁切授权片段并解析浏览器的单段读取请求。"""

import io
import json
import math
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

UPLOAD_LIMIT = 64 * 1024 * 1024
MAX_SECONDS = 6 * 3600
_INPUT_FLAGS = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm"]


@dataclass(frozen=True)
class Media:
    """承载验证后的媒体内容和毫秒级时间轴，文本无二进制内容。"""

    data: bytes
    kind: str
    mime: str
    duration_ms: int = 0


def run_codec(args: list[str], timeout: int = 30) -> bytes:
    """调用固定媒体工具。args 为 list[str] 参数，timeout 为 int 秒，返回 bytes 标准输出，异常转为脱敏 HTTPException。"""
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=True)
        return result.stdout
    except FileNotFoundError:
        raise HTTPException(503, "缺少 ffmpeg 或 ffprobe，请检查媒体工具安装") from None
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "媒体处理超时，请缩短片段后重试") from None
    except (subprocess.CalledProcessError, OSError):
        # 编码器错误可能包含文件路径或原始元数据，不能直接进入响应或普通日志。
        raise HTTPException(422, "无法解码媒体，请检查文件完整性、编码或音轨") from None


def probe(path: Path) -> dict:
    """探测 path（Path 临时视频），返回 dict 流属性，格式或解码异常抛 HTTPException。"""
    result = run_codec([
        "ffprobe", "-v", "error", *_INPUT_FLAGS, "-show_entries",
        "format=duration,format_name:stream=codec_type,codec_name,width,height,duration,start_time",
        "-of", "json", str(path),
    ], 10)
    try:
        return json.loads(result)
    except ValueError:
        raise HTTPException(422, "探测结果无效") from None


def checked_output(path: Path) -> bytes:
    """读取 path（Path 编码产物），返回受限 bytes，超限或空文件抛 HTTPException，磁盘故障抛 OSError。"""
    if not 0 < path.stat().st_size <= UPLOAD_LIMIT:
        raise HTTPException(413, "处理后的媒体为空或超过 64 MiB")
    return path.read_bytes()


def clean_video(data: bytes) -> Media:
    """校验、重封装 data（bytes 原片），返回 Media，编码、长度或工具错误抛 HTTPException，临时存储故障抛 OSError。"""
    with tempfile.TemporaryDirectory() as directory:
        src = Path(directory, "input")
        src.write_bytes(data)
        metadata = probe(src)
        video = next((stream for stream in metadata.get("streams", []) if stream["codec_type"] == "video"), {})
        try:
            seconds = float(metadata["format"]["duration"])
        except (KeyError, ValueError, TypeError):
            raise HTTPException(422, "视频必须提供可验证的时长") from None
        if not math.isfinite(seconds) or not 0.1 <= seconds <= MAX_SECONDS:
            raise HTTPException(422, "视频长度应介于 0.1 秒与 6 小时之间")
        if not 0 < video.get("width", 0) * video.get("height", 0) <= 4096 * 2160:
            raise HTTPException(422, "视频分辨率无效或超过 4K")
        is_mp4 = "mp4" in metadata["format"]["format_name"]
        extension = "mp4" if is_mp4 else "webm"
        if video["codec_name"] not in ({"h264", "av1"} if is_mp4 else {"vp8", "vp9", "av1"}):
            raise HTTPException(415, "仅支持浏览器可播放的 MP4 或 WebM 编码")
        # 排除图像附件、字幕、章节、定位标签和未选用的音轨，避免泄露原始文件信息。
        dst = Path(directory, f"clean.{extension}")
        run_codec([
            "ffmpeg", "-v", "error", "-xerror", *_INPUT_FLAGS, "-i", str(src), "-map", "0:v:0",
            "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1", "-c", "copy",
            *(["-movflags", "+faststart"] if is_mp4 else []), str(dst),
        ])
        # 仅有可解析容器还不够，至少要能解出首帧。
        frame = run_codec(["ffmpeg", "-v", "error", "-xerror", *_INPUT_FLAGS, "-i", str(dst),
                           "-frames:v", "1", "-vf", "scale=8:8", "-f", "rawvideo", "pipe:1"])
        if not frame:
            raise HTTPException(422, "视频缺少可解码的画面")
        seconds = float(probe(dst)["format"]["duration"])
        if not 0.1 <= seconds <= MAX_SECONDS:
            raise HTTPException(422, "视频重封装后长度异常")
        return Media(checked_output(dst), "video", f"video/{extension}", round(seconds * 1000))


def sanitize_media(data: bytes | None) -> Media:
    """按文件签名验证 data（bytes 或 None 表示文本），返回 Media，非法或超限文件抛 HTTPException。"""
    if data is None:
        return Media(b"", "text", "")
    if not data:
        raise HTTPException(422, "上传文件为空")
    if len(data) > UPLOAD_LIMIT:
        raise HTTPException(413, "上传大小超过 64 MiB")
    if data[4:8] == b"ftyp" or data.startswith(b"\x1aE\xdf\xa3"):
        return clean_video(data)
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > 16_000_000 or getattr(image, "is_animated", False):
                raise HTTPException(422, "仅接受不超过 1600 万像素的静态图片")
            # 根据 EXIF 先校正方向，重新编码时清空评论、定位以及自定义文本块。
            clean = ImageOps.exif_transpose(image).convert("RGBA" if image.has_transparency_data else "RGB")
            clean.info.clear()
            out = io.BytesIO()
            clean.save(out, format="PNG")
            if out.tell() > UPLOAD_LIMIT:
                raise HTTPException(413, "图片解码后过大")
            return Media(out.getvalue(), "image", "image/png")
    except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError):
        raise HTTPException(415, "需要有效的 PNG、JPEG、WebP、MP4 或 WebM 文件") from None


def transcode(data: bytes, start_ms: int, end_ms: int, *, audio: bool = False) -> bytes:
    """转码 data 视频 bytes 的 [start_ms,end_ms) 整数毫秒区间，audio 布尔值选择 ASR 音频，返回 bytes，失败抛 HTTPException 或 OSError。"""
    with tempfile.TemporaryDirectory() as directory:
        src = Path(directory, "input")
        src.write_bytes(data)
        dst = Path(directory, "speech.mp3" if audio else "segment.mp4")
        start = f"{start_ms / 1000:.3f}"
        length = f"{(end_ms - start_ms) / 1000:.3f}"
        if audio:
            # 语音识别只上传选中时间段的单声道音频，不向外部发送原片。
            if end_ms - start_ms > 2_400_000:
                raise HTTPException(422, "请将视频分成不超过 40 分钟的片段再做语音识别")
            options = ["-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k"]
        else:
            # 精确重编码阻止 GOP 关键帧向前泄漏。补一个 0 秒黑帧让浏览器保留绝对时间轴，
            # 可变帧率避免为两小时后的片段编码两小时黑屏，授权首帧强制为可跳转的关键帧。
            filters = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
            if start_ms:
                filters += f",tpad=start=1,setpts='if(eq(N,0),0,PTS-1/(FRAME_RATE*TB)+{start}/TB)'"

            options = ["-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-threads", "2",
                       "-vf", filters, "-pix_fmt", "yuv420p", "-af", f"asetpts=PTS+{start}/TB",
                       "-fps_mode", "vfr", "-force_key_frames", start, "-bf", "0",
                       "-preset", "veryfast", "-crf", "24", "-c:a", "aac", "-movflags", "+faststart",
                       ]
        run_codec(["ffmpeg", "-v", "error", "-xerror", *_INPUT_FLAGS, "-ss", start, "-t", length, "-i", str(src),
                    "-map_metadata", "-1", "-map_chapters", "-1", *options,
                   "-fs", str(UPLOAD_LIMIT + 1), str(dst)], 60)
        content = checked_output(dst)
        if not audio:
            stream = next((s for s in probe(dst)["streams"] if s["codec_type"] == "video"), None)
            if not stream or float(stream.get("duration", 0)) <= 0:
                raise HTTPException(422, "区间没有有效画面，请调整分段边界")
        return content


def byte_range(value: str | None, size: int) -> tuple[int, int]:
    """解析 value（str 或 None 请求头）和 size（int 总字节），返回 tuple[int,int] 闭区间，无效范围抛 HTTPException 416。"""
    if value is None:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", value.strip())
    if match and any(match.groups()):
        first, last = match.groups()
        start = int(first) if first else max(size - int(last), 0)
        end = min(int(last), size - 1) if first and last else size - 1
        if 0 <= start <= end < size:
            return start, end
    raise HTTPException(416, "仅支持有效的单段字节范围",
                        headers={"Content-Range": f"bytes */{size}", "Cache-Control": "private, no-store"})
