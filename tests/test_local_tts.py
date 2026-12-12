import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import local_tts
from offline_config import load_offline


class LocalTtsTest(unittest.TestCase):
    def test_factory_passes_config_and_rejects_unknown_engine(self):
        cfg = load_offline({})["tts"]
        with patch.object(local_tts, "IndicParlerEngine") as engine:
            local_tts.make_engine(cfg)
            engine.assert_called_once_with(cfg)
        cfg["engine"] = "missing"
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            local_tts.make_engine(cfg)

    def test_fake_engine_returns_audio(self):
        cfg = load_offline({})["tts"]
        cfg["engine"] = "fake"
        engine = local_tts.make_engine(cfg)
        audio = engine.synthesize("मराठी कथा", voice="test", seed=1)
        self.assertGreater(len(audio), 0)
        self.assertEqual(audio.dtype.name, "float32")


if __name__ == "__main__":
    unittest.main()
