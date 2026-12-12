import subprocess
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import test_audio_sample as sample
import transcribe


class AudioSampleTest(unittest.TestCase):
    def run_sample(self, omit_narration=False, fail_narration=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                audio.writeframes(b"\x01\x00" * 16000 + b"\x02\x00" * 32000 + b"\x03\x00" * 32000)

            calls = []
            real_run = subprocess.run
            ffmpeg = sample.resolve_binary("ffmpeg", ROOT)

            def run(command, **kwargs):
                if str(command[0]) == str(ffmpeg):
                    return real_run(command, **kwargs)
                script = Path(command[1]).name
                calls.append(script)
                out = Path(command[command.index("--output-dir") + 1])
                if script == "transcribe.py":
                    with wave.open(str(command[2]), "rb") as audio:
                        self.assertEqual(audio.getnframes(), 32000)
                        self.assertEqual(audio.readframes(1), b"\x02\x00")
                    (out / "source.txt").write_text("story", encoding="utf-8")
                elif script == "translate.py":
                    (out / "source_marathi.txt").write_text("story", encoding="utf-8")
                elif script == "refine_marathi.py":
                    (out / "source_marathi_refined.txt").write_text("story", encoding="utf-8")
                elif script == "generate_tts.py":
                    self.assertEqual(Path(command[command.index("--source-audio") + 1]), out / "source.wav")
                    self.assertEqual(command[command.index("--voice") + 1], "Charon")
                    if fail_narration:
                        raise subprocess.CalledProcessError(1, command)
                    if not omit_narration:
                        (out / "marathi-kore-full.wav").write_bytes(b"audio")
                else:
                    self.fail(f"Unexpected stage: {script}")
                return subprocess.CompletedProcess(command, 0)

            argv = ["test_audio_sample.py", str(source), "--start", "1", "--seconds", "2", "--voice", "Charon"]
            with patch.object(sample, "ROOT", root), patch.object(
                sample, "resolve_binary", return_value=ffmpeg
            ), patch.object(sample.subprocess, "run", side_effect=run), patch.object(sys, "argv", argv):
                if fail_narration:
                    with self.assertRaisesRegex(RuntimeError, r"Retry this sample with:"):
                        sample.main()
                elif omit_narration:
                    with self.assertRaisesRegex(RuntimeError, "Resume with:"):
                        sample.main()
                else:
                    sample.main()
            self.assertEqual(calls, [
                "transcribe.py", "translate.py", "refine_marathi.py", "generate_tts.py",
            ])
            dirs = list((root / "data" / "audio-tests").iterdir())
            self.assertEqual(len(dirs), 1)
            self.assertFalse((root / "data" / "audio").exists())
            self.assertFalse((root / "data" / "transcripts").exists())
            self.assertFalse((root / "data" / "translations").exists())

    def test_runs_only_selected_section_through_narration(self):
        self.run_sample()

    def test_missing_narration_surfaces_resume_command(self):
        self.run_sample(omit_narration=True)

    def test_failed_narration_surfaces_retry_command(self):
        self.run_sample(fail_narration=True)

    def test_url_uses_downloader_source_metadata(self):
        process = MagicMock()
        process.stdout = iter(["downloading\n", "PIPELINE_METADATA|video|input/audio/video.wav\n"])
        process.wait.return_value = 0
        with patch.object(sample.subprocess, "Popen", return_value=process) as popen:
            path = sample.download_audio("https://example.com/video")
        self.assertEqual(path, ROOT / "input/audio/video.wav")
        self.assertEqual(popen.call_args.args[0][-1], "https://example.com/video")

    def test_rejects_invalid_duration(self):
        with self.assertRaises(SystemExit), patch.object(
            sys, "argv", ["test_audio_sample.py", "unused.wav", "--seconds", "0"]
        ):
            sample.main()

    def test_transcription_writes_to_sample_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.wav"
            source.write_bytes(b"input")
            model = types.SimpleNamespace(transcribe=lambda *args, **kwargs: (
                [types.SimpleNamespace(text="test")],
                types.SimpleNamespace(language="en", language_probability=1.0),
            ))
            with patch.object(transcribe, "ROOT", root), patch.object(
                transcribe, "WhisperModel", return_value=model
            ):
                transcribe.transcribe(source, root / "sample")
            self.assertEqual((root / "sample" / "source.txt").read_text(), "test")
            self.assertFalse((root / "data" / "transcripts").exists())


if __name__ == "__main__":
    unittest.main()
