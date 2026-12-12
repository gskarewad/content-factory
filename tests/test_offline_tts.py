import json
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_tts_offline import generate_narration
from local_tts import FakeEngine
from offline_config import load_offline


class OfflineTtsTest(unittest.TestCase):
    def test_timeline_matches_final_wav_and_chunks_resume(self):
        converter = types.ModuleType("num_to_words")
        converter.num_to_word = lambda n, lang: str(n)
        cfg = load_offline({})["tts"]
        cfg["sample_rate"] = 8000
        engine = FakeEngine(cfg)
        text = "ही एक मराठी कथा आहे. पुढे एक घटना घडते.\n\nनंतर कथा संपते."
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "story.txt"
            source.write_text(text, encoding="utf-8")
            with patch.dict(sys.modules, {"num_to_words": converter}), \
                 patch.object(engine, "synthesize", wraps=engine.synthesize) as synthesize:
                generate_narration(source, "id-offline", root / "normal", cfg, 1, "Sunita", engine)
                self.assertEqual(synthesize.call_count, 3)
                generate_narration(source, "id-offline", root / "normal", cfg, 1, "Sunita", engine)
                self.assertEqual(synthesize.call_count, 3)
                generate_narration(source, "id-offline", root / "fast", cfg, 1.5, "Sunita", engine)
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    generate_narration(source, "id-offline", root / "normal", cfg, 1.5, "Sunita", engine)
            normal = json.loads((root / "normal" / "timeline.json").read_text())
            fast = json.loads((root / "fast" / "timeline.json").read_text())
            with wave.open(str(root / "normal" / "marathi-full.wav"), "rb") as wav:
                self.assertEqual(normal["total_samples"], wav.getnframes())
            self.assertLess(fast["total_seconds"], normal["total_seconds"])
            self.assertEqual(normal["utterances"][0]["start"], 0)
            self.assertLess(normal["utterances"][0]["end"], normal["utterances"][1]["start"])

    def test_bad_audio_fails_without_final_narration(self):
        converter = types.ModuleType("num_to_words")
        converter.num_to_word = lambda n, lang: str(n)
        cfg = load_offline({})["tts"]
        cfg.update(sample_rate=8000, max_retries=0)
        engine = FakeEngine(cfg)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "story.txt"
            source.write_text("खूप मोठी गोष्ट", encoding="utf-8")
            with patch.dict(sys.modules, {"num_to_words": converter}), \
                 patch.object(engine, "synthesize", return_value=[0.1] * 10):
                with self.assertRaisesRegex(RuntimeError, "failed duration QA"):
                    generate_narration(source, "id-offline", root / "out", cfg, 1, "Sunita", engine)
            self.assertFalse((root / "out" / "marathi-full.wav").exists())


if __name__ == "__main__":
    unittest.main()
