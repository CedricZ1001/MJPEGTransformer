from __future__ import annotations

import unittest
from pathlib import Path

from converter import ConversionResult, ExitCode
from mjpeg_gui import FOLDER_MODE, SINGLE_MODE, BatchProgress, build_options


class GuiOptionTests(unittest.TestCase):
    def test_single_mode_builds_single_file_options(self) -> None:
        options = build_options(
            SINGLE_MODE,
            Path("C:/input/video.mp4"),
            Path("C:/output/video.mjpeg"),
            recursive=True,
            overwrite=True,
            quality=4,
        )

        self.assertEqual(options.output, Path("C:/output/video.mjpeg"))
        self.assertIsNone(options.output_dir)
        self.assertFalse(options.recursive)
        self.assertTrue(options.overwrite)

    def test_folder_mode_builds_directory_options(self) -> None:
        options = build_options(
            FOLDER_MODE,
            Path("C:/input"),
            Path("C:/output"),
            recursive=True,
            overwrite=False,
            quality=3,
        )

        self.assertIsNone(options.output)
        self.assertEqual(options.output_dir, Path("C:/output"))
        self.assertTrue(options.recursive)
        self.assertFalse(options.overwrite)


class BatchProgressTests(unittest.TestCase):
    def test_overall_progress_includes_current_file_fraction(self) -> None:
        progress = BatchProgress(total=4, completed=1, active_fraction=0.5)

        self.assertEqual(progress.overall_percent(), 37.5)

    def test_result_counts_and_progress_are_updated(self) -> None:
        progress = BatchProgress(total=3, active_fraction=0.75)
        progress.record_result(_result("success", ExitCode.SUCCESS))
        progress.record_result(_result("skipped", ExitCode.OUTPUT_CONFLICT))
        progress.record_result(_result("failed", ExitCode.INVALID_INPUT))

        self.assertEqual((progress.completed, progress.succeeded, progress.skipped, progress.failed), (3, 1, 1, 1))
        self.assertEqual(progress.overall_percent(), 100.0)

    def test_cancelled_result_is_counted_separately(self) -> None:
        progress = BatchProgress(total=2)
        progress.record_result(_result("cancelled", ExitCode.CANCELLED))

        self.assertEqual(progress.cancelled, 1)
        self.assertEqual(progress.failed, 0)


def _result(status: str, exit_code: ExitCode) -> ConversionResult:
    return ConversionResult(Path("input.mp4"), Path("output.mjpeg"), status, status, exit_code)


if __name__ == "__main__":
    unittest.main()
