import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from offline_config import load_offline, stage_signature, work_id


class OfflineConfigTest(unittest.TestCase):
    def test_defaults_are_independent_and_overrides_are_merged(self):
        cfg = load_offline({"offline": {"scenes": {"seconds_per_image": 30}}})
        self.assertEqual(cfg["scenes"]["seconds_per_image"], 30)
        cfg["tts"]["speakers"]["male"] = "changed"
        self.assertEqual(load_offline({})["tts"]["speakers"]["male"], "Sanjay")

    def test_invalid_settings_are_rejected(self):
        for settings in (
            {"offline": {"tts": {"speech_speed": 3}}},
            {"offline": {"scenes": {"min_seconds": 40}}},
            {"offline": {"tts": {"unknown": 1}}},
            {"offline": {"gpu": {"profile": "unknown"}}},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                load_offline(settings)

    def test_t4_profile_applies_defaults_and_preserves_explicit_overrides(self):
        cfg = load_offline({"offline": {
            "gpu": {"profile": "t4"},
            "images": {"sizes": {"landscape": [896, 512]}},
        }})
        self.assertEqual(cfg["tts"]["dtype"], "float16")
        self.assertEqual(cfg["images"]["dtype"], "float16")
        self.assertTrue(cfg["images"]["cpu_offload"])
        self.assertEqual(cfg["images"]["sizes"]["landscape"], [896, 512])
        self.assertEqual(cfg["images"]["sizes"]["portrait"], [576, 1024])
        self.assertEqual(cfg["gpu"]["min_free_vram_gb"], 12)
        self.assertEqual(load_offline({})["tts"]["dtype"], "bfloat16")
        self.assertEqual(load_offline({})["gpu"]["min_free_vram_gb"], 20)

    def test_signature_depends_on_input_and_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.txt"
            path.write_text("one")
            first = stage_signature("tts", {"speed": 1}, [path])
            self.assertEqual(first, stage_signature("tts", {"speed": 1}, [path]))
            self.assertNotEqual(first, stage_signature("tts", {"speed": 2}, [path]))
            path.write_text("two")
            self.assertNotEqual(first, stage_signature("tts", {"speed": 1}, [path]))

    def test_work_id_rejects_paths(self):
        self.assertEqual(work_id("abc_123"), "abc_123-offline")
        with self.assertRaises(ValueError):
            work_id("../video")


if __name__ == "__main__":
    unittest.main()
