import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from common import ffprobe_duration
from offline_config import load_offline
from render_offline import render_range
from verify_video import probe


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
            info = probe(output)
            streams = {stream["codec_type"]: stream for stream in info["streams"]}
            self.assertEqual(streams["video"]["codec_name"], "h264")
            self.assertEqual(streams["audio"]["codec_name"], "aac")
            self.assertEqual((streams["video"]["width"], streams["video"]["height"]), (160, 90))
            for kind in ("video", "audio"):
                self.assertLessEqual(abs(float(streams[kind]["duration"]) - 4.0), 0.1)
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

    def test_batched_crossfades_keep_portrait_audio_and_video_synchronized(self):
        if not (Path(__file__).resolve().parents[1] / "bin" / "ffmpeg").exists() and not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg is not available")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "audio.wav"
            with wave.open(str(audio), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0\0" * 8000 * 10)
            scenes = []
            for index in range(10):
                (root / f"scene-{index + 1:04d}.png").write_bytes(
                    b"P6\n8 8\n255\n" + bytes([index * 20, 50, 100]) * 64
                )
                scenes.append({"index": index, "start": index, "end": index + 1})
            cfg = load_offline({})["render"]
            cfg.update(fps=10, transition_seconds=0.4, workers=1, upscale_factor=1, merge_batch=3)
            output = root / "portrait.mp4"
            render_range(scenes, audio, root, output, [90, 160], cfg, False, label="Part 1")
            streams = {stream["codec_type"]: stream for stream in probe(output)["streams"]}
            for kind in ("video", "audio"):
                self.assertLessEqual(abs(float(streams[kind]["duration"]) - 10.0), 0.1)

    def test_scene_with_optional_motion_clip_keeps_duration(self):
        if not (Path(__file__).resolve().parents[1] / "bin" / "ffmpeg").exists() and not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg is not available")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scene-0001.png").write_bytes(
                b"P6\n8 8\n255\n" + b"\xff\x00\x00" * 64)
            motion_dir = root / "motion"
            motion_dir.mkdir()
            shutil.which("ffmpeg")
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                "-i", "color=c=blue:s=16x16:r=8:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                str(motion_dir / "scene-0001.mp4")], check=True)
            audio = root / "audio.wav"
            with wave.open(str(audio), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0\0" * 8000 * 4)
            cfg = load_offline({})["render"]
            cfg.update(fps=10, transition_seconds=0, transition="cut",
                       workers=1, upscale_factor=1)
            output = root / "motion-video.mp4"
            render_range([{"index": 0, "start": 0, "end": 4}], audio, root, output,
                         [160, 90], cfg, False, motion_dir=motion_dir)
            self.assertLessEqual(abs(ffprobe_duration(output) - 4.0), 0.1)
            sidecar = root / "_clips" / "motion-video" / "clip-0001.json"
            signature = json.loads(sidecar.read_text())
            self.assertIsNotNone(signature["motion_clip"])
            self.assertEqual(signature["clip"]["frames"], 40)


if __name__ == "__main__":
    unittest.main()
