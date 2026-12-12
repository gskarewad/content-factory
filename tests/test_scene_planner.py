import sys
import unittest
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from offline_config import load_offline
from scene_planner import plan_scenes


class ScenePlannerTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_offline({})["scenes"]

    @staticmethod
    def utterances(count, duration=5):
        return [
            {"start": i * duration, "end": (i + 1) * duration, "text": str(i), "paragraph": i // 4}
            for i in range(count)
        ]

    def test_scenes_cover_audio_and_keep_all_text_in_order(self):
        utterances = self.utterances(100)
        scenes = plan_scenes(utterances, 500, self.cfg)
        self.assertEqual(scenes[0]["start"], 0)
        self.assertEqual(scenes[-1]["end"], 500)
        for first, second in zip(scenes, scenes[1:]):
            self.assertEqual(first["end"], second["start"])
            self.assertEqual(first["utterances"][1] + 1, second["utterances"][0])
        self.assertEqual(scenes[-1]["utterances"][1], 99)
        self.assertLessEqual(scenes[0]["end"], 15)

    def test_overlong_utterance_warns_instead_of_dropping_text(self):
        with warnings.catch_warnings(record=True) as caught:
            scenes = plan_scenes(self.utterances(1, 50), 50, self.cfg)
        self.assertEqual(scenes[0]["end"], 50)
        self.assertTrue(caught)

    def test_invalid_timestamps_fail(self):
        with self.assertRaises(ValueError):
            plan_scenes([{"start": 2, "end": 1}], 10, self.cfg)


if __name__ == "__main__":
    unittest.main()
