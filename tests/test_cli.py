from __future__ import annotations

import unittest

from mp4_to_mjpeg import build_parser, quality_value


class CliValidationTests(unittest.TestCase):
    def test_quality_accepts_valid_range(self) -> None:
        self.assertEqual(quality_value("2"), 2)
        self.assertEqual(quality_value("31"), 31)

    def test_quality_rejects_out_of_range(self) -> None:
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["input.mp4", "--quality", "1"])

    def test_output_options_are_mutually_exclusive(self) -> None:
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["input.mp4", "-o", "out.mjpeg", "--output-dir", "out"])

    def test_output_describes_raw_mjpeg_file(self) -> None:
        arguments = build_parser().parse_args(["input.mp4", "--output", "out.mjpeg"])
        self.assertEqual(str(arguments.output), "out.mjpeg")


if __name__ == "__main__":
    unittest.main()
