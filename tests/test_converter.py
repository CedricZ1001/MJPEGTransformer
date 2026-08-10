from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from converter import ConversionOptions, ConversionResult, ExitCode, convert_all, convert_one, discover_inputs, resolve_output_path
from ffmpeg_runner import FfmpegTools, build_transcode_arguments


class ConverterPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.input_directory = self.root / "输入"
        self.input_directory.mkdir()
        self.video = self.input_directory / "sample.mp4"
        self.video.write_bytes(b"placeholder")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_discover_input_file(self) -> None:
        self.assertEqual(discover_inputs(self.video, recursive=False), (self.video.resolve(),))

    def test_discover_directory_non_recursive(self) -> None:
        nested = self.input_directory / "nested"
        nested.mkdir()
        nested_video = nested / "nested.mp4"
        nested_video.write_bytes(b"placeholder")
        (self.input_directory / "other.MP4").write_bytes(b"placeholder")

        found = discover_inputs(self.input_directory, recursive=False)

        self.assertEqual(found, ((self.input_directory / "other.MP4").resolve(), self.video.resolve()))
        self.assertNotIn(nested_video.resolve(), found)

    def test_resolve_directory_output_keeps_relative_structure(self) -> None:
        nested = self.input_directory / "nested"
        nested.mkdir()
        nested_video = nested / "clip.mp4"
        nested_video.write_bytes(b"placeholder")
        options = self._options(output_dir=self.root / "输出", recursive=True)

        output = resolve_output_path(options, nested_video.resolve())

        self.assertEqual(output, (self.root / "输出" / "nested" / "clip.mjpeg").resolve())

    def test_discovery_excludes_output_directory_inside_source(self) -> None:
        output_directory = self.input_directory / "converted"
        output_directory.mkdir()
        output_video = output_directory / "previous.mp4"
        output_video.write_bytes(b"placeholder")

        found = discover_inputs(self.input_directory, recursive=True, excluded_directory=output_directory)

        self.assertEqual(found, (self.video.resolve(),))

    def test_batch_does_not_exclude_all_files_when_output_equals_input(self) -> None:
        output_directory = self.input_directory
        options = self._options(output_dir=output_directory, recursive=True)
        with patch("converter.convert_one", return_value=_result(self.video, "success", ExitCode.SUCCESS)) as mocked:
            summary = convert_all(options, self._tools())

        self.assertEqual(summary.succeeded, 1)
        mocked.assert_called_once()

    def test_existing_output_is_skipped_without_overwrite(self) -> None:
        output = self.input_directory / "sample.mjpeg"
        output.write_bytes(b"existing")
        result = convert_one(self.video, output, self._options(), self._tools())

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.exit_code, ExitCode.OUTPUT_CONFLICT)

    def test_non_mjpeg_output_is_rejected_before_conversion(self) -> None:
        result = convert_one(self.video, self.input_directory / "invalid.avi", self._options(), self._tools())

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.exit_code, ExitCode.INVALID_ARGUMENTS)

    def test_batch_reports_total_and_each_result(self) -> None:
        other = self.input_directory / "other.mp4"
        other.write_bytes(b"placeholder")
        totals: list[int] = []
        results: list[ConversionResult] = []
        with patch("converter.convert_one") as mocked:
            mocked.side_effect = [
                _result(other, "skipped", ExitCode.OUTPUT_CONFLICT),
                _result(self.video, "success", ExitCode.SUCCESS),
            ]
            summary = convert_all(
                self._options(),
                self._tools(),
                on_batch_started=totals.append,
                on_item_result=results.append,
            )

        self.assertEqual(totals, [2])
        self.assertEqual([result.status for result in results], ["skipped", "success"])
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.succeeded, 1)

    def test_batch_continues_after_a_failed_file(self) -> None:
        other = self.input_directory / "other.mp4"
        other.write_bytes(b"placeholder")
        options = self._options()
        with patch("converter.convert_one") as mocked:
            mocked.side_effect = [
                _result(other, "failed", ExitCode.INVALID_INPUT),
                _result(self.video, "success", ExitCode.SUCCESS),
            ]
            summary = convert_all(options, self._tools())

        self.assertEqual(summary.failed, 1)
        self.assertEqual(summary.succeeded, 1)
        self.assertEqual(summary.exit_code, ExitCode.INVALID_INPUT)

    def test_cancelled_result_stops_remaining_files(self) -> None:
        other = self.input_directory / "other.mp4"
        other.write_bytes(b"placeholder")
        options = self._options()
        cancelled = _result(other, "cancelled", ExitCode.CANCELLED)
        with patch("converter.convert_one", return_value=cancelled) as mocked:
            summary = convert_all(options, self._tools())

        self.assertEqual(summary.cancelled, 1)
        self.assertEqual(summary.exit_code, ExitCode.CANCELLED)
        mocked.assert_called_once()

    def test_pre_cancelled_batch_does_not_start_files(self) -> None:
        cancellation = threading.Event()
        cancellation.set()
        with patch("converter.convert_one") as mocked:
            summary = convert_all(self._options(), self._tools(), cancel_event=cancellation)

        self.assertEqual(summary.results, ())
        mocked.assert_not_called()

    def _options(self, output_dir: Path | None = None, recursive: bool = False) -> ConversionOptions:
        return ConversionOptions(
            source=self.input_directory,
            output=None,
            output_dir=output_dir,
            recursive=recursive,
            overwrite=False,
            quality=3,
            quiet=True,
        )

    def _tools(self) -> FfmpegTools:
        executable = self.root / "ffmpeg.exe"
        return FfmpegTools(executable, executable.with_name("ffprobe.exe"))


def _result(source: Path, status: str, exit_code: ExitCode) -> ConversionResult:
    return ConversionResult(source, source.with_suffix(".mjpeg"), status, status, exit_code)


class FfmpegArgumentTests(unittest.TestCase):
    def test_builds_fixed_raw_mjpeg_arguments(self) -> None:
        tools = FfmpegTools(Path("C:/tools/ffmpeg.exe"), Path("C:/tools/ffprobe.exe"))
        arguments = build_transcode_arguments(
            tools,
            Path("C:/输入/video.mp4"),
            Path("C:/输出/.video.partial.mjpeg"),
            quality=4,
        )

        self.assertEqual(Path(arguments[0]), Path("C:/tools/ffmpeg.exe"))
        self.assertIn("mjpeg", arguments)
        self.assertIn("-an", arguments)
        self.assertEqual(arguments[arguments.index("-vf") + 1], "scale=360:360")
        self.assertEqual(arguments[arguments.index("-pix_fmt") + 1], "yuvj420p")
        self.assertEqual(arguments[arguments.index("-q:v") + 1], "4")
        self.assertEqual(arguments[arguments.index("-f") + 1], "mjpeg")
        self.assertEqual(Path(arguments[-1]), Path("C:/输出/.video.partial.mjpeg"))


if __name__ == "__main__":
    unittest.main()
