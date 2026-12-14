import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import render_offline
import render_portrait
from common import ffprobe_duration
from offline_config import load_offline
from run_pipeline import portrait_complete
from verify_video import probe


class PortraitShortsTest(unittest.TestCase):
    def test_opening_segments_and_modes(self):
        self.assertEqual(render_portrait.opening_segments(90), [(0, 30), (30, 60)])
        self.assertEqual(render_portrait.opening_segments(35), [(0, 30), (30, 35)])
        self.assertEqual(render_portrait.opening_segments(30), [(0, 30)])
        self.assertEqual(render_portrait.opening_segments(12), [(0, 12)])
        with self.assertRaises(ValueError):
            render_portrait.opening_segments(0)
        with self.assertRaises(ValueError):
            render_portrait.portrait_mode({"output": {"portrait_mode": "unknown"}})

    def test_old_manifest_is_full_mode_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "part-1.mp4").write_bytes(b"video")
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"parts": [{"filename": "part-1.mp4"}]}))
            self.assertTrue(portrait_complete(root, manifest, "full"))
            self.assertFalse(portrait_complete(root, manifest, "opening"))

    def test_online_and_offline_render_opening_clips(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "audio.wav"
            with wave.open(str(audio), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                samples = (int(12000 * math.sin(2 * math.pi * (300 if i < 30 * 8000 else 600) * i / 8000))
                           for i in range(61 * 8000))
                wav.writeframes(b"".join(struct.pack("<h", sample) for sample in samples))
            image = root / "image.png"
            image.write_bytes(b"P6\n8 8\n255\n" + b"\xff\x00\x00" * 64)
            online = root / "online"
            args = ["render_portrait.py", "--video-id", "test", "--audio", str(audio),
                    "--image", str(image), "--output-dir", str(online), "--width", "90",
                    "--height", "160", "--no-label"]
            with patch.object(sys, "argv", args), patch.object(render_portrait, "load_settings", return_value={}):
                render_portrait.main()

            scenes = [{"index": 0, "start": 0, "end": 29.8},
                      {"index": 1, "start": 29.8, "end": 31},
                      {"index": 2, "start": 31, "end": 61}]
            for index in range(3):
                (root / f"scene-{index + 1:04d}.png").write_bytes(image.read_bytes())
            scene_file = root / "scenes.json"
            scene_file.write_text(json.dumps({"scenes": scenes, "total_seconds": 61}))
            offline = root / "offline"
            cfg = load_offline({})["render"]
            cfg.update(fps=10, transition_seconds=0.4, workers=1, upscale_factor=1, portrait_size=[90, 160])
            args = ["render_offline.py", "--video-id", "test", "--orientation", "portrait",
                    "--audio", str(audio), "--scenes", str(scene_file), "--scenes-dir", str(root),
                    "--output-dir", str(offline)]
            with patch.object(sys, "argv", args), patch.object(render_offline, "load_settings", return_value={}), \
                 patch.object(render_offline, "load_offline", return_value={"render": cfg}):
                render_offline.main()

            for output in (online, offline):
                manifest = json.loads((output / "manifest.json").read_text())
                self.assertEqual(manifest["portrait_mode"], "opening")
                self.assertEqual([(p["start_seconds"], p["end_seconds"]) for p in manifest["parts"]],
                                 [(0, 30), (30, 60)])
                for part in manifest["parts"]:
                    video = output / part["filename"]
                    self.assertLessEqual(abs(ffprobe_duration(video) - 30), 0.1)
                    streams = {stream["codec_type"]: stream for stream in probe(video)["streams"]}
                    for kind in ("audio", "video"):
                        self.assertLessEqual(abs(float(streams[kind]["duration"]) - 30), 0.1)
                    pcm = subprocess.run(
                        [str(render_portrait.FFMPEG), "-v", "error", "-ss", "2", "-i", str(video),
                         "-t", "1", "-f", "s16le", "-ac", "1", "-ar", "8000", "-"],
                        capture_output=True, check=True,
                    ).stdout
                    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
                    crossings = sum(a < 0 <= b for a, b in zip(samples, samples[1:]))
                    expected = 300 if part["part_number"] == 1 else 600
                    self.assertLess(abs(crossings - expected), 10)


if __name__ == "__main__":
    unittest.main()
