import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_video


class VerifyVideoTest(unittest.TestCase):
    def test_stricter_tolerance_rejects_duration_mismatch(self):
        info = {"streams": [{"codec_type": "video", "codec_name": "h264", "width": 854, "height": 480},
                            {"codec_type": "audio", "codec_name": "aac"}],
                "format": {"duration": "11"}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "video.mp4"
            path.write_bytes(b"video")
            with patch.object(verify_video, "probe", return_value=info):
                verify_video.verify_one(path, 10, 854, 480)
                with self.assertRaisesRegex(SystemExit, "0.25 seconds"):
                    verify_video.verify_one(path, 10, 854, 480, 0.25)


if __name__ == "__main__":
    unittest.main()
