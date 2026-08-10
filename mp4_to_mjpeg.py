#!/usr/bin/env python3
"""开发和自动化用：将 MP4 转换为固定 360×360 裸 MJPEG 流。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from converter import ConversionOptions, ExitCode, convert_all
from ffmpeg_runner import FfmpegUnavailableError, locate_tools

VERSION = "2.0.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mp4_to_mjpeg.py",
        description="使用内置或指定的 FFmpeg 将 MP4 转为 360×360 的裸 MJPEG 流。",
    )
    parser.add_argument("input", type=Path, help="输入 MP4 文件或包含 MP4 的目录")
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument("-o", "--output", type=Path, help="单文件输入的目标 .mjpeg 文件")
    output_group.add_argument("--output-dir", type=Path, help="输出根目录；目录输入时保留相对目录结构")
    parser.add_argument("--recursive", action="store_true", help="目录输入时递归扫描子目录")
    parser.add_argument("--overwrite", action="store_true", help="允许替换已存在的输出文件")
    parser.add_argument("--quality", type=quality_value, default=3, metavar="2-31", help="JPEG 质量值（越小质量越高），默认：3")
    parser.add_argument("--ffmpeg-path", type=Path, help="仅开发调试使用：指定 ffmpeg.exe")
    parser.add_argument("--quiet", action="store_true", help="不显示每个文件的转换进度")
    parser.add_argument("--version", action="version", version=f"mp4-to-mjpeg {VERSION}")
    return parser


def quality_value(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("质量必须是 2 到 31 的整数。") from error
    if not 2 <= parsed <= 31:
        raise argparse.ArgumentTypeError("质量必须在 2 到 31 之间。")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    source = args.input.expanduser()
    if source.is_dir() and args.output is not None:
        parser.error("目录输入不能使用 --output；请使用 --output-dir。")

    options = ConversionOptions(
        source=source,
        output=args.output,
        output_dir=args.output_dir,
        recursive=args.recursive,
        overwrite=args.overwrite,
        quality=args.quality,
        quiet=args.quiet,
    )
    try:
        tools = locate_tools(args.ffmpeg_path)
        summary = convert_all(options, tools, None if args.quiet else print)
    except ValueError as error:
        print(f"错误：{error}", file=sys.stderr)
        return int(ExitCode.INVALID_INPUT)
    except FfmpegUnavailableError as error:
        print(f"错误：{error}", file=sys.stderr)
        return int(ExitCode.FFMPEG_UNAVAILABLE)
    except KeyboardInterrupt:
        print("已取消转换。", file=sys.stderr)
        return int(ExitCode.CANCELLED)
    except Exception as error:
        print(f"发生未预期错误：{error}", file=sys.stderr)
        return int(ExitCode.INTERNAL_ERROR)

    for result in summary.results:
        if result.status == "success" and not args.quiet:
            continue
        stream = sys.stderr if result.status == "failed" else sys.stdout
        print(f"{result.status.upper()}：{result.source} - {result.message}", file=stream)
    print(
        f"汇总：成功 {summary.succeeded}，跳过 {summary.skipped}，失败 {summary.failed}。",
        file=sys.stderr if summary.failed else sys.stdout,
    )
    return int(summary.exit_code)


if __name__ == "__main__":
    raise SystemExit(main())
