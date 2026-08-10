"""FFmpeg/FFprobe 调用、内置工具定位与裸 MJPEG 格式验证。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

OUTPUT_WIDTH = 360
OUTPUT_HEIGHT = 360
OUTPUT_PIXEL_FORMAT = "yuvj420p"


class FfmpegError(RuntimeError):
    """FFmpeg 调用失败时的基础异常。"""


class FfmpegUnavailableError(FfmpegError):
    """无法定位或运行 FFmpeg/FFprobe。"""


class MediaProbeError(FfmpegError):
    """媒体元数据检查或输出格式验证失败。"""


class TranscodeError(FfmpegError):
    """转码进程以非零状态退出。"""


class ConversionCancelledError(FfmpegError):
    """用户请求停止当前转换。"""


@dataclass(frozen=True)
class MediaInfo:
    """转换所需的少量输入媒体元数据。"""

    codec_name: str
    duration_seconds: float | None
    format_names: tuple[str, ...]


@dataclass(frozen=True)
class RawMjpegInfo:
    """经过结构验证的裸 MJPEG 流属性。"""

    frame_count: int
    width: int
    height: int
    sampling: str


@dataclass(frozen=True)
class FfmpegTools:
    """一对已经定位的 FFmpeg 与 FFprobe 可执行文件。"""

    ffmpeg: Path
    ffprobe: Path


def locate_tools(ffmpeg_path: str | Path | None = None) -> FfmpegTools:
    """定位内置工具；显式路径优先，PATH 仅作为最后回退。"""
    suffix = ".exe" if os.name == "nt" else ""
    if ffmpeg_path is not None:
        ffmpeg = _resolve_executable(Path(ffmpeg_path), "ffmpeg")
    else:
        ffmpeg = next(
            (
                candidate
                for directory in _bundled_tool_directories()
                for candidate in (directory / f"ffmpeg{suffix}",)
                if candidate.is_file()
            ),
            None,
        )
        if ffmpeg is None:
            found = shutil.which("ffmpeg")
            if found is None:
                raise FfmpegUnavailableError(
                    "未找到内置 FFmpeg。请重新下载完整的 MP4ToMJPEG.exe，或联系提供者。"
                )
            ffmpeg = Path(found).resolve()

    sibling_probe = ffmpeg.with_name(f"ffprobe{suffix}")
    if sibling_probe.is_file():
        ffprobe = sibling_probe.resolve()
    else:
        found_probe = shutil.which("ffprobe")
        if found_probe is None:
            raise FfmpegUnavailableError(
                f"已找到 FFmpeg：{ffmpeg}，但没有找到配套的 ffprobe.exe。"
            )
        ffprobe = Path(found_probe).resolve()

    _check_runnable(ffmpeg, "ffmpeg")
    _check_runnable(ffprobe, "ffprobe")
    return FfmpegTools(ffmpeg=ffmpeg, ffprobe=ffprobe)


def probe_video(tools: FfmpegTools, source: Path) -> MediaInfo:
    """读取首条输入视频流；没有可读取视频流时抛出 MediaProbeError。"""
    arguments = [
        str(tools.ffprobe),
        "-v",
        "error",
        "-show_entries",
        "format=format_name,duration:stream=codec_name,codec_type",
        "-of",
        "json",
        str(source),
    ]
    try:
        completed = subprocess.run(
            arguments,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            **_no_window_options(),
        )
    except OSError as error:
        raise FfmpegUnavailableError(f"无法运行 ffprobe：{tools.ffprobe}。{error}") from error

    if completed.returncode != 0:
        detail = _last_nonempty_line(completed.stderr)
        raise MediaProbeError(f"无法读取输入媒体“{source}”。{detail}")

    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise MediaProbeError(f"ffprobe 未返回可解析的媒体信息：{source}") from error

    video_stream = next(
        (stream for stream in document.get("streams", []) if stream.get("codec_type") == "video"),
        None,
    )
    if video_stream is None:
        raise MediaProbeError(f"输入文件不包含视频流：{source}")

    raw_duration = document.get("format", {}).get("duration")
    try:
        duration_seconds = float(raw_duration) if raw_duration is not None else None
    except (TypeError, ValueError):
        duration_seconds = None

    names = tuple(
        name.strip() for name in document.get("format", {}).get("format_name", "").split(",") if name.strip()
    )
    return MediaInfo(
        codec_name=str(video_stream.get("codec_name", "unknown")),
        duration_seconds=duration_seconds,
        format_names=names,
    )


def verify_raw_mjpeg(output: Path) -> RawMjpegInfo:
    """验证连续 baseline JPEG 帧组成的 360×360 4:2:0 裸 MJPEG 流。"""
    if not output.is_file() or output.stat().st_size == 0:
        raise MediaProbeError(f"FFmpeg 没有生成有效输出文件：{output}")

    data = output.read_bytes()
    if data.startswith(b"RIFF"):
        raise MediaProbeError("输出是 RIFF/AVI 容器，不是要求的裸 MJPEG 流。")
    if not data.startswith(b"\xff\xd8"):
        raise MediaProbeError("输出未以 JPEG SOI 标记开头，不是裸 MJPEG 流。")

    offset = 0
    frame_count = 0
    while offset < len(data):
        end, width, height, sampling = _parse_baseline_jpeg(data, offset)
        if width != OUTPUT_WIDTH or height != OUTPUT_HEIGHT:
            raise MediaProbeError(
                f"第 {frame_count + 1} 帧尺寸为 {width}×{height}，应为 {OUTPUT_WIDTH}×{OUTPUT_HEIGHT}。"
            )
        if sampling != "4:2:0":
            raise MediaProbeError(f"第 {frame_count + 1} 帧色度采样为 {sampling}，应为 4:2:0。")
        frame_count += 1
        offset = end

    if offset != len(data) or frame_count == 0:
        raise MediaProbeError("裸 MJPEG 帧边界不完整。")
    return RawMjpegInfo(frame_count, OUTPUT_WIDTH, OUTPUT_HEIGHT, "4:2:0")


def build_transcode_arguments(
    tools: FfmpegTools,
    source: Path,
    temporary_output: Path,
    quality: int,
) -> list[str]:
    """构建固定规格的裸 MJPEG 参数，且不经 shell 拼接执行。"""
    return [
        str(tools.ffmpeg),
        "-hide_banner",
        "-nostdin",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}",
        "-c:v",
        "mjpeg",
        "-pix_fmt",
        OUTPUT_PIXEL_FORMAT,
        "-q:v",
        str(quality),
        "-f",
        "mjpeg",
        "-progress",
        "pipe:1",
        "-nostats",
        "-y",
        str(temporary_output),
    ]


def run_transcode(
    arguments: list[str],
    duration_seconds: float | None,
    on_progress: Callable[[float | None, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """执行 FFmpeg、读取进度，并响应显式取消请求。"""
    stderr_lines: deque[str] = deque(maxlen=80)
    try:
        process = subprocess.Popen(
            arguments,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **_no_window_options(),
        )
    except OSError as error:
        raise FfmpegUnavailableError(f"无法启动 FFmpeg：{arguments[0]}。{error}") from error

    stderr_thread = threading.Thread(
        target=_drain_stderr,
        args=(process.stderr, stderr_lines),
        name="ffmpeg-stderr-reader",
        daemon=True,
    )
    stderr_thread.start()
    conversion_finished = threading.Event()
    cancellation_watcher = _start_cancellation_watcher(process, cancel_event, conversion_finished)

    current_time: str | None = None
    try:
        assert process.stdout is not None
        for raw_line in process.stdout:
            key, separator, value = raw_line.rstrip("\r\n").partition("=")
            if not separator:
                continue
            if key in {"out_time_us", "out_time_ms"}:
                current_time = value
            elif key == "progress" and on_progress is not None:
                on_progress(_progress_fraction(current_time, duration_seconds), value)
        return_code = process.wait()
    except KeyboardInterrupt:
        _stop_process(process)
        raise
    finally:
        conversion_finished.set()
        if process.poll() is None:
            _stop_process(process)
        stderr_thread.join(timeout=2)
        if cancellation_watcher is not None:
            cancellation_watcher.join(timeout=1)

    if cancel_event is not None and cancel_event.is_set():
        raise ConversionCancelledError("已取消转换。")
    if return_code != 0:
        detail = "\n".join(stderr_lines) or "FFmpeg 未提供诊断信息。"
        raise TranscodeError(f"FFmpeg 转码失败（退出码 {return_code}）。\n{detail}")


def _parse_baseline_jpeg(data: bytes, start: int) -> tuple[int, int, int, str]:
    if data[start : start + 2] != b"\xff\xd8":
        raise MediaProbeError("JPEG 帧没有 SOI 开始标记。")

    position = start + 2
    width = height = 0
    sampling: str | None = None
    saw_baseline = False
    in_entropy_data = False

    while position < len(data):
        marker, position = _next_jpeg_marker(data, position, in_entropy_data)
        if marker == 0xD9:
            if not saw_baseline or sampling is None:
                raise MediaProbeError("JPEG 帧缺少 baseline SOF0 信息。")
            return position, width, height, sampling
        if marker == 0xD8:
            raise MediaProbeError("JPEG 帧中出现了嵌套 SOI 标记。")
        if marker == 0xC2:
            raise MediaProbeError("检测到 progressive JPEG；要求 baseline JPEG。")
        if marker in {0x01, *range(0xD0, 0xD8)}:
            continue
        if position + 2 > len(data):
            raise MediaProbeError("JPEG 段长度不完整。")
        length = int.from_bytes(data[position : position + 2], "big")
        if length < 2 or position + length > len(data):
            raise MediaProbeError("JPEG 段长度非法或文件被截断。")
        payload = data[position + 2 : position + length]
        position += length

        if marker == 0xC0:
            if len(payload) < 6:
                raise MediaProbeError("baseline JPEG SOF0 段不完整。")
            if payload[0] != 8:
                raise MediaProbeError("JPEG 精度不是 8-bit。")
            height = int.from_bytes(payload[1:3], "big")
            width = int.from_bytes(payload[3:5], "big")
            component_count = payload[5]
            if component_count != 3 or len(payload) != 6 + component_count * 3:
                raise MediaProbeError("JPEG 不是三分量 YCbCr 图像。")
            component_sampling = [payload[7 + index * 3] for index in range(component_count)]
            if component_sampling != [0x22, 0x11, 0x11]:
                raise MediaProbeError("JPEG 色度采样不是 4:2:0。")
            sampling = "4:2:0"
            saw_baseline = True
        elif marker == 0xDA:
            if not saw_baseline:
                raise MediaProbeError("JPEG 在 SOF0 之前开始扫描。")
            in_entropy_data = True

    raise MediaProbeError("JPEG 帧缺少 EOI 结束标记。")


def _next_jpeg_marker(data: bytes, position: int, in_entropy_data: bool) -> tuple[int, int]:
    while position < len(data):
        if data[position] != 0xFF:
            if in_entropy_data:
                position += 1
                continue
            raise MediaProbeError("JPEG 标记之间存在非法数据。")
        position += 1
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position >= len(data):
            break
        marker = data[position]
        position += 1
        if in_entropy_data and marker == 0x00:
            continue
        return marker, position
    raise MediaProbeError("JPEG 文件在标记中途结束。")


def _bundled_tool_directories() -> tuple[Path, ...]:
    directories: list[Path] = []
    extraction_root = getattr(sys, "_MEIPASS", None)
    if extraction_root:
        directories.append(Path(extraction_root) / "ffmpeg_bin")
    executable_directory = Path(sys.executable).resolve().parent
    directories.append(executable_directory / "ffmpeg_bin")
    directories.append(Path(__file__).resolve().parent / "vendor" / "ffmpeg" / "bin")
    return tuple(dict.fromkeys(directories))


def _resolve_executable(path: Path, tool_name: str) -> Path:
    candidate = path.expanduser()
    if candidate.is_dir():
        suffix = ".exe" if os.name == "nt" else ""
        candidate = candidate / f"{tool_name}{suffix}"
    if not candidate.is_file():
        raise FfmpegUnavailableError(f"未找到 {tool_name} 可执行文件：{candidate}")
    return candidate.resolve()


def _check_runnable(path: Path, name: str) -> None:
    try:
        completed = subprocess.run(
            [str(path), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            **_no_window_options(),
        )
    except OSError as error:
        raise FfmpegUnavailableError(f"无法运行 {name}：{path}。{error}") from error
    if completed.returncode != 0:
        raise FfmpegUnavailableError(f"{name} 无法正常执行：{path}")


def _start_cancellation_watcher(
    process: subprocess.Popen[str],
    cancel_event: threading.Event | None,
    conversion_finished: threading.Event,
) -> threading.Thread | None:
    if cancel_event is None:
        return None

    def watch() -> None:
        if cancel_event.wait() and not conversion_finished.is_set():
            _stop_process(process)

    watcher = threading.Thread(target=watch, name="ffmpeg-cancellation-watcher", daemon=True)
    watcher.start()
    return watcher


def _drain_stderr(stream: object, lines: deque[str]) -> None:
    if stream is None:
        return
    for line in stream:  # type: ignore[union-attr]
        stripped = line.rstrip()
        if stripped:
            lines.append(stripped)


def _stop_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _no_window_options() -> dict[str, int]:
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


def _progress_fraction(raw_time: str | None, duration_seconds: float | None) -> float | None:
    if raw_time is None or not duration_seconds or duration_seconds <= 0:
        return None
    try:
        # FFmpeg 的 out_time_ms 字段在 progress 协议中以微秒表示。
        elapsed_seconds = int(raw_time) / 1_000_000
    except ValueError:
        return None
    return min(1.0, max(0.0, elapsed_seconds / duration_seconds))


def _last_nonempty_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""
