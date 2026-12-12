import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from common import ffprobe_duration
from offline_config import load_offline
from render_offline import render_range


class OfflineRenderTest(unittest.TestCase):
    def test_two_scenes_render_with_crossfade_and_reuse_clips(self):
        if not (Path(__file__).resolve().parents[1] / "bin" / "ffmpeg").exists() and not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg is not available")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index, rgb in enumerate((b"\xff\x00\x00", b"\x00\x00\xff"), 1):
                (root / f"scene-{index:04d}.png").write_bytes(b"P6\n8 8\n255\n" + rgb * 64)
            audio = root / "audio.wav"
            with wave.open(str(audio), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0\0" * 8000 * 4)
            scenes = [{"index": 0, "start": 0.0, "end": 2.0},
                      {"index": 1, "start": 2.0, "end": 4.0}]
            cfg = load_offline({})["render"]
            cfg.update(fps=10, transition_seconds=0.4, workers=1, upscale_factor=1)
            output = root / "video.mp4"
            render_range(scenes, audio, root, output, [160, 90], cfg, False)
            self.assertLessEqual(abs(ffprobe_duration(output) - 4.0), 0.1)
            clip = root / "_clips" / "video" / "clip-0001.mp4"
            modified = clip.stat().st_mtime_ns
            second = root / "_clips" / "video" / "clip-0002.mp4"
            second_modified = second.stat().st_mtime_ns
            render_range(scenes, audio, root, output, [160, 90], cfg, False)
            self.assertEqual(clip.stat().st_mtime_ns, modified)
            (root / "scene-0002.png").write_bytes(b"P6\n8 8\n255\n" + b"\x00\xff\x00" * 64)
            render_range(scenes, audio, root, output, [160, 90], cfg, False)
            self.assertEqual(clip.stat().st_mtime_ns, modified)
            self.assertNotEqual(second.stat().st_mtime_ns, second_modified)


if __name__ == "__main__":
    unittest.main()
