"""MP4 到固定规格裸 MJPEG 的单文件和目录批处理业务逻辑。"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Callable, Iterable

from ffmpeg_runner import (
    ConversionCancelledError,
    FfmpegError,
    FfmpegTools,
    MediaProbeError,
    RawMjpegInfo,
    TranscodeError,
    build_transcode_arguments,
    probe_video,
    run_transcode,
    verify_raw_mjpeg,
)


class ExitCode(IntEnum):
    SUCCESS = 0
    INTERNAL_ERROR = 1
    INVALID_ARGUMENTS = 2
    INVALID_INPUT = 3
    OUTPUT_CONFLICT = 4
    FFMPEG_UNAVAILABLE = 5
    TRANSCODE_FAILED = 6
    OUTPUT_VALIDATION_FAILED = 7
    CANCELLED = 8


@dataclass(frozen=True)
class ConversionOptions:
    source: Path
    output: Path | None
    output_dir: Path | None
    recursive: bool
    overwrite: bool
    quality: int
    quiet: bool


@dataclass(frozen=True)
class ConversionResult:
    source: Path
    output: Path
    status: str
    message: str
    exit_code: ExitCode
    raw_mjpeg_info: RawMjpegInfo | None = None


@dataclass(frozen=True)
class ConversionSummary:
    results: tuple[ConversionResult, ...]

    @property
    def succeeded(self) -> int:
        return sum(result.status == "success" for result in self.results)

    @property
    def skipped(self) -> int:
        return sum(result.status == "skipped" for result in self.results)

    @property
    def failed(self) -> int:
        return sum(result.status == "failed" for result in self.results)

    @property
    def cancelled(self) -> int:
        return sum(result.status == "cancelled" for result in self.results)

    @property
    def exit_code(self) -> ExitCode:
        failures = [result.exit_code for result in self.results if result.status == "failed"]
        if failures:
            return max(failures)
        if self.cancelled:
            return ExitCode.CANCELLED
        if self.succeeded == 0 and self.skipped > 0:
            return ExitCode.OUTPUT_CONFLICT
        return ExitCode.SUCCESS


def discover_inputs(
    source: Path,
    recursive: bool,
    excluded_directory: Path | None = None,
) -> tuple[Path, ...]:
    """返回一个文件或目录中所有 MP4 输入，按路径排序以保证输出稳定。"""
    resolved = source.expanduser().resolve()
    if resolved.is_file():
        if resolved.suffix.lower() != ".mp4":
            raise ValueError(f"输入文件必须是 .mp4：{resolved}")
        return (resolved,)
    if not resolved.is_dir():
        raise ValueError(f"输入路径不存在或不是文件夹：{resolved}")

    excluded = excluded_directory.expanduser().resolve() if excluded_directory is not None else None
    iterator: Iterable[Path] = resolved.rglob("*") if recursive else resolved.glob("*")
    return tuple(
        sorted(
            path.resolve()
            for path in iterator
            if path.is_file()
            and path.suffix.lower() == ".mp4"
            and (excluded is None or not path.resolve().is_relative_to(excluded))
        )
    )


def resolve_output_path(options: ConversionOptions, input_file: Path) -> Path:
    """生成最终裸 MJPEG 路径；目录模式使用 output_dir 时保留相对目录结构。"""
    source = options.source.expanduser().resolve()
    if source.is_file() and options.output is not None:
        return options.output.expanduser().resolve()

    filename = f"{input_file.stem}.mjpeg"
    if options.output_dir is None:
        return input_file.with_name(filename)

    output_dir = options.output_dir.expanduser().resolve()
    if source.is_dir():
        relative_parent = input_file.relative_to(source).parent
        return output_dir / relative_parent / filename
    return output_dir / filename


def convert_all(
    options: ConversionOptions,
    tools: FfmpegTools,
    report: Callable[[str], None] | None = None,
    on_progress: Callable[[Path, float | None, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    on_batch_started: Callable[[int], None] | None = None,
    on_item_result: Callable[[ConversionResult], None] | None = None,
) -> ConversionSummary:
    """转换输入目标中的所有 MP4；单个失败不会中断目录批处理。"""
    source_root = options.source.expanduser().resolve()
    output_root = options.output_dir.expanduser().resolve() if options.output_dir is not None else None
    excluded_directory = output_root if source_root.is_dir() and output_root is not None and output_root != source_root and output_root.is_relative_to(source_root) else None
    inputs = discover_inputs(options.source, options.recursive, excluded_directory)
    if not inputs:
        raise ValueError(f"没有在输入目录找到 MP4 文件：{options.source}")
    if source_root.is_dir() and options.output is not None:
        raise ValueError("目录输入不能使用 --output；请使用 --output-dir。")
    if on_batch_started is not None:
        on_batch_started(len(inputs))

    results: list[ConversionResult] = []
    for input_file in inputs:
        if cancel_event is not None and cancel_event.is_set():
            break
        output = resolve_output_path(options, input_file)
        result = convert_one(input_file, output, options, tools, report, on_progress, cancel_event)
        results.append(result)
        if on_item_result is not None:
            on_item_result(result)
        if result.exit_code == ExitCode.CANCELLED:
            break
    return ConversionSummary(tuple(results))


def convert_one(
    source: Path,
    output: Path,
    options: ConversionOptions,
    tools: FfmpegTools,
    report: Callable[[str], None] | None = None,
    on_progress: Callable[[Path, float | None, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> ConversionResult:
    """将一个 MP4 写为经过结构验证的裸 MJPEG，失败不会留下最终半成品。"""
    source = source.resolve()
    output = output.resolve()
    if output.suffix.lower() != ".mjpeg":
        return _failed(source, output, ExitCode.INVALID_ARGUMENTS, "导出文件必须使用 .mjpeg 扩展名。")
    if source == output:
        return _failed(source, output, ExitCode.INVALID_ARGUMENTS, "输入和输出路径不能相同。")
    if output.exists() and not options.overwrite:
        return ConversionResult(source, output, "skipped", "输出文件已存在（允许覆盖后可替换）。", ExitCode.OUTPUT_CONFLICT)

    temporary = output.with_name(f".{output.stem}.{uuid.uuid4().hex}.partial.mjpeg")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        media_info = probe_video(tools, source)
        _report(report, f"开始转换：{source} -> {output}")
        if on_progress is not None:
            on_progress(source, 0.0, "started")
        arguments = build_transcode_arguments(tools, source, temporary, options.quality)

        def update_progress(fraction: float | None, state: str) -> None:
            if on_progress is not None:
                on_progress(source, fraction, state)
            if fraction is not None and not options.quiet and state == "continue":
                _report(report, f"进度：{int(fraction * 100)}% ({source.name})")

        run_transcode(arguments, media_info.duration_seconds, update_progress, cancel_event)
        raw_info = verify_raw_mjpeg(temporary)
        if output.exists() and not options.overwrite:
            raise OSError("转换期间目标文件已被创建；为保护现有文件，未覆盖它。")
        temporary.replace(output)
        _report(report, f"完成：{output}（{raw_info.frame_count} 帧）")
        if on_progress is not None:
            on_progress(source, 1.0, "completed")
        return ConversionResult(source, output, "success", "转换完成。", ExitCode.SUCCESS, raw_info)
    except ConversionCancelledError as error:
        _cleanup(temporary)
        return ConversionResult(source, output, "cancelled", str(error), ExitCode.CANCELLED)
    except KeyboardInterrupt:
        _cleanup(temporary)
        raise
    except TranscodeError as error:
        _cleanup(temporary)
        return _failed(source, output, ExitCode.TRANSCODE_FAILED, str(error))
    except MediaProbeError as error:
        output_validation_failed = temporary.exists()
        _cleanup(temporary)
        code = ExitCode.OUTPUT_VALIDATION_FAILED if output_validation_failed else ExitCode.INVALID_INPUT
        return _failed(source, output, code, str(error))
    except FfmpegError as error:
        _cleanup(temporary)
        return _failed(source, output, ExitCode.FFMPEG_UNAVAILABLE, str(error))
    except OSError as error:
        _cleanup(temporary)
        return _failed(source, output, ExitCode.OUTPUT_CONFLICT, f"无法写入输出文件：{error}")


def _failed(source: Path, output: Path, exit_code: ExitCode, message: str) -> ConversionResult:
    return ConversionResult(source, output, "failed", message, exit_code)


def _cleanup(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _report(reporter: Callable[[str], None] | None, message: str) -> None:
    if reporter is not None:
        reporter(message)
