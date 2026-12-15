import base64
import io
import json
import os
import sys
import tempfile
import types
import unittest
import wave
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import generate_tts
import narration


def wav_bytes(frames=b"\0\0" * 800):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(frames)
    return buffer.getvalue()


def audio_response():
    block = types.SimpleNamespace(type="audio", data=base64.b64encode(wav_bytes()).decode())
    step = types.SimpleNamespace(type="model_output", content=[block, block], error=None)
    return types.SimpleNamespace(status="completed", steps=[step], output_audio=None)


class NarrationTest(unittest.TestCase):
    def test_tts_stage_retries_unavailable_models_and_counts_requests(self):
        unavailable = generate_tts.genai.errors.ServerError(
            503, {"error": {"status": "UNAVAILABLE", "message": "high demand"}}
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config/settings.json").write_text(json.dumps({
                "models": {"tts": "tts", "tts_lite": "lite", "refinement": "analysis"}
            }))
            source = root / "story.txt"
            source.write_text("Test narration.", encoding="utf-8")
            original = root / "original.wav"
            original.write_bytes(wav_bytes())
            output_dir = root / "sample"
            client = MagicMock()
            client.interactions.create.side_effect = [unavailable, unavailable, unavailable, audio_response()]
            plan = [{"text": "Test narration.", "style": "conversational"}]
            argv = ["generate_tts.py", str(source), "--video-id", "test",
                    "--source-audio", str(original), "--output-dir", str(output_dir)]
            binaries = {name: generate_tts.resolve_binary(name, ROOT) for name in ("ffmpeg", "ffprobe")}
            with patch.object(generate_tts, "ROOT", root), \
                 patch.object(generate_tts.genai, "Client", return_value=client), \
                 patch.object(generate_tts, "detect_narrator_voice",
                              side_effect=[unavailable, ("unknown", "Kore")]) as detect, \
                 patch.object(generate_tts, "delivery_plan", side_effect=[unavailable, plan]) as delivery, \
                 patch.object(generate_tts, "resolve_binary", side_effect=lambda name, _: binaries[name]), \
                 patch("time.sleep") as sleep, patch.object(sys, "argv", argv), \
                 patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True):
                generate_tts.main()
            self.assertEqual(detect.call_count, 2)
            self.assertEqual(delivery.call_count, 2)
            self.assertEqual(client.interactions.create.call_count, 4)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [10, 10, 10, 20, 40])
            self.assertEqual(json.loads((root / "data/tts-usage.json").read_text())[date.today().isoformat()]["tts"], 4)
            self.assertTrue((output_dir / "marathi-kore-full.wav").is_file())

    def test_unavailable_retry_exhaustion_and_other_errors(self):
        unavailable = generate_tts.genai.errors.ServerError(
            503, {"error": {"status": "UNAVAILABLE", "message": "high demand"}}
        )
        other = generate_tts.genai.errors.ServerError(
            500, {"error": {"status": "INTERNAL", "message": "error"}}
        )
        operation = MagicMock(side_effect=unavailable)
        with patch("time.sleep") as sleep:
            with self.assertRaises(generate_tts.genai.errors.ServerError):
                generate_tts.retry_unavailable(operation, "test")
            self.assertEqual(operation.call_count, 4)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [10, 20, 40])
            sleep.reset_mock()
            operation.reset_mock(side_effect=True)
            operation.side_effect = other
            with self.assertRaises(generate_tts.genai.errors.ServerError):
                generate_tts.retry_unavailable(operation, "test")
            self.assertEqual(operation.call_count, 1)
            sleep.assert_not_called()

    def test_tts_retry_respects_daily_limit_and_records_failed_progress(self):
        unavailable = generate_tts.genai.errors.ServerError(
            503, {"error": {"status": "UNAVAILABLE", "message": "high demand"}}
        )
        for initial_usage in (0, 9):
            with self.subTest(initial_usage=initial_usage), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "config").mkdir()
                (root / "data").mkdir()
                (root / "config/settings.json").write_text(json.dumps({
                    "models": {"tts": "tts", "tts_lite": "lite", "refinement": "analysis"}
                }))
                (root / "data/tts-usage.json").write_text(json.dumps({
                    date.today().isoformat(): {"tts": initial_usage}
                }))
                source = root / "story.txt"
                source.write_text("Test narration.", encoding="utf-8")
                output_dir = root / "sample"
                client = MagicMock()
                client.interactions.create.side_effect = unavailable
                plan = [{"text": "Test narration.", "style": "conversational"}]
                argv = ["generate_tts.py", str(source), "--video-id", "test",
                        "--voice", "Kore", "--output-dir", str(output_dir)]
                with patch.object(generate_tts, "ROOT", root), \
                     patch.object(generate_tts.genai, "Client", return_value=client), \
                     patch.object(generate_tts, "delivery_plan", return_value=plan), \
                     patch.object(generate_tts, "resolve_binary", return_value=Path("/bin/true")), \
                     patch("time.sleep") as sleep, patch.object(sys, "argv", argv), \
                     patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True):
                    if initial_usage:
                        generate_tts.main()
                    else:
                        with self.assertRaises(generate_tts.genai.errors.ServerError):
                            generate_tts.main()
                self.assertEqual(client.interactions.create.call_count, 1 if initial_usage else 4)
                self.assertEqual([call.args[0] for call in sleep.call_args_list],
                                 [] if initial_usage else [10, 20, 40])
                progress = json.loads((output_dir / "tts-progress.json").read_text())
                self.assertEqual(progress["chunks"]["1"]["status"], "pending_quota" if initial_usage else "failed")
                usage = json.loads((root / "data/tts-usage.json").read_text())
                self.assertEqual(usage[date.today().isoformat()]["tts"], 10 if initial_usage else 4)
                self.assertFalse((output_dir / "marathi-kore-full.wav").exists())

    def test_long_narration_remains_within_existing_character_limit(self):
        source = ("अ" * 4000 + "। ") * 4
        chunks = narration.split_chunks(source)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 7000 for chunk in chunks))
        self.assertEqual("".join(chunks).replace(" ", ""), source.replace(" ", ""))

    def test_delivery_plan_preserves_text_and_rejects_bad_labels(self):
        text = ("पहिलं वाक्य. " * 60) + "पुढे काय झालं?"
        client = MagicMock()
        passages = narration.split_passages(text)
        self.assertGreater(len(passages), 1)
        client.models.generate_content.return_value.text = json.dumps({
            "styles": ["suspenseful"] * len(passages)
        })
        plan = narration.delivery_plan(client, "model", text)
        self.assertEqual("".join(item["text"] for item in plan), text)
        client.models.generate_content.return_value.text = '{"styles": ["unexpected"]}'
        with self.assertRaisesRegex(RuntimeError, "missing or invalid"):
            narration.delivery_plan(client, "model", text)

    def test_narrator_detection_handles_ambiguous_audio(self):
        client = MagicMock()
        voices = {"masculine": "Charon", "feminine": "Kore"}
        with patch.object(narration, "audio_samples", return_value=[]):
            for presentation, expected in (("masculine", "Charon"), ("unknown", "Kore")):
                client.models.generate_content.return_value.text = json.dumps({
                    "presentation": presentation
                })
                self.assertEqual(
                    narration.detect_narrator_voice(client, "model", "audio", "ffmpeg", "ffprobe", voices),
                    (presentation, expected),
                )
            config = client.models.generate_content.call_args.kwargs["config"]
            self.assertEqual(config["response_json_schema"]["required"], ["presentation"])

    def test_invalid_narrator_analysis_reports_failure_and_override(self):
        client = MagicMock()
        client.models.generate_content.return_value.text = '{"other": "value"}'
        with patch.object(narration, "audio_samples", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, r"KeyError.*--voice Kore"):
                narration.detect_narrator_voice(
                    client, "model", "audio", "ffmpeg", "ffprobe",
                    {"masculine": "Charon", "feminine": "Kore"},
                )

    def test_source_audio_samples_are_valid_wav(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "original.wav"
            source.write_bytes(wav_bytes(b"\0\0" * 16000))
            samples = narration.audio_samples(
                source,
                generate_tts.resolve_binary("ffmpeg", ROOT),
                generate_tts.resolve_binary("ffprobe", ROOT),
            )
            self.assertTrue(samples)
            for sample in samples:
                self.assertEqual(sample.inline_data.mime_type, "audio/wav")
                with wave.open(io.BytesIO(sample.inline_data.data), "rb") as audio:
                    self.assertGreater(audio.getnframes(), 0)
                    self.assertEqual(audio.getframerate(), 16000)

    def test_multiple_audio_blocks_are_joined_and_incomplete_rejected(self):
        result = generate_tts.audio_from_response(audio_response())
        with wave.open(io.BytesIO(result), "rb") as audio:
            self.assertEqual(audio.getnframes(), 1600)
        response = audio_response()
        response.status = "incomplete"
        with self.assertRaisesRegex(RuntimeError, "did not complete"):
            generate_tts.audio_from_response(response)

    def test_tts_preserves_voice_styles_and_resume_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config/settings.json").write_text(json.dumps({
                "models": {"tts": "tts", "tts_lite": "lite", "refinement": "analysis"},
                "output": {"speech_speed": 1.625},
            }))
            source = root / "story.txt"
            source.write_text(("पहिलं वाक्य. " * 60) + "पुढे काय झालं?", encoding="utf-8")
            original = root / "original.wav"
            original.write_bytes(wav_bytes())
            client = MagicMock()
            passage_count = len(narration.split_passages(source.read_text(encoding="utf-8")))
            client.models.generate_content.return_value.text = json.dumps({
                "styles": ["suspenseful"] * passage_count
            })
            client.interactions.create.return_value = audio_response()
            output_dir = root / "sample"
            argv = [
                "generate_tts.py", str(source), "--video-id", "test", "--source-audio", str(original),
                "--output-dir", str(output_dir),
            ]
            binaries = {
                name: generate_tts.resolve_binary(name, ROOT)
                for name in ("ffmpeg", "ffprobe")
            }
            with patch.object(generate_tts, "ROOT", root), patch.object(
                generate_tts.genai, "Client", return_value=client
            ), patch.object(
                generate_tts, "detect_narrator_voice", return_value=("masculine", "Charon")
            ) as detect, patch.object(
                generate_tts, "resolve_binary", side_effect=lambda name, _: binaries[name]
            ), patch.object(sys, "argv", argv), patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
                generate_tts.main()
                self.assertTrue((output_dir / "marathi-kore-full.wav").is_file())
                self.assertFalse((root / "data" / "audio" / "test").exists())
                request = client.interactions.create.call_args.kwargs
                self.assertEqual(request["generation_config"]["speech_config"], [{"voice": "Charon"}])
                parts = request["input"][0]["content"]
                self.assertGreater(len(parts), 1)
                self.assertEqual("".join(part["text"] for part in parts), source.read_text(encoding="utf-8"))
                self.assertTrue(all(part["annotations"][0]["style"] == "quiet, suspenseful" for part in parts))
                generate_tts.main()
                self.assertEqual(client.interactions.create.call_count, 1)
                self.assertEqual(client.models.generate_content.call_count, 1)
                self.assertEqual(detect.call_count, 1)
                source.write_text("पूर्णपणे वेगळी गोष्ट.", encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    generate_tts.main()


if __name__ == "__main__":
    unittest.main()
