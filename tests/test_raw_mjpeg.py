from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ffmpeg_runner import MediaProbeError, verify_raw_mjpeg


def baseline_jpeg(width: int = 360, height: int = 360, progressive: bool = False) -> bytes:
    sof_marker = b"\xff\xc2" if progressive else b"\xff\xc0"
    sof_payload = (
        b"\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03"
        + b"\x01\x22\x00"
        + b"\x02\x11\x01"
        + b"\x03\x11\x01"
    )
    sof = sof_marker + (len(sof_payload) + 2).to_bytes(2, "big") + sof_payload
    sos_payload = b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00"
    sos = b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    return b"\xff\xd8" + sof + sos + b"\x00\xff\xd9"


class RawMjpegValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary_directory.name) / "output.mjpeg"

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_valid_baseline_frames_are_accepted(self) -> None:
        self.path.write_bytes(baseline_jpeg() + baseline_jpeg())

        result = verify_raw_mjpeg(self.path)

        self.assertEqual(result.frame_count, 2)
        self.assertEqual((result.width, result.height, result.sampling), (360, 360, "4:2:0"))

    def test_progressive_jpeg_is_rejected(self) -> None:
        self.path.write_bytes(baseline_jpeg(progressive=True))

        with self.assertRaisesRegex(MediaProbeError, "progressive"):
            verify_raw_mjpeg(self.path)

    def test_wrong_dimensions_are_rejected(self) -> None:
        self.path.write_bytes(baseline_jpeg(width=320))

        with self.assertRaisesRegex(MediaProbeError, "尺寸"):
            verify_raw_mjpeg(self.path)

    def test_avi_header_is_rejected(self) -> None:
        self.path.write_bytes(b"RIFF" + baseline_jpeg())

        with self.assertRaisesRegex(MediaProbeError, "AVI"):
            verify_raw_mjpeg(self.path)

    def test_project_sample_matches_expected_raw_format(self) -> None:
        sample = Path(__file__).resolve().parents[1] / "my0.mjpeg"
        if not sample.is_file():
            self.skipTest("项目中没有 my0.mjpeg 样本")

        result = verify_raw_mjpeg(sample)

        self.assertEqual((result.frame_count, result.width, result.height, result.sampling), (1500, 360, 360, "4:2:0"))


if __name__ == "__main__":
    unittest.main()
