import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import scene_prompts
import story_bible


class GeminiSceneTest(unittest.TestCase):
    def test_story_bible_reuses_completed_map_chunks(self):
        settings = {"models": {"refinement": "gemini-test"}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "story.txt"
            source.write_text("कथा", encoding="utf-8")
            output = root / "images"
            with patch.object(story_bible, "request_json", side_effect=[
                {"characters": [], "locations": [], "setting": "village"},
                {"marathi_title": "कथा", "characters": [], "locations": []},
                {"marathi_title": "कथा", "characters": [], "locations": []},
            ]) as request:
                story_bible.create_bible(source, "id-offline", output, settings, object())
                story_bible.create_bible(source, "id-offline", output, settings, object())
            self.assertEqual(request.call_count, 3)
            self.assertEqual(json.loads((output / "story_metadata.json").read_text())["marathi_title"], "कथा")

    def test_scene_prompt_retries_invalid_ids_and_resumes(self):
        settings = {"models": {"refinement": "gemini-test"}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            timeline = root / "timeline.json"
            bible = root / "story_metadata.json"
            output = root / "scenes.json"
            timeline.write_text(json.dumps({"total_seconds": 5, "utterances": [
                {"start": 0, "end": 5, "text": "कथा", "paragraph": 0}
            ]}), encoding="utf-8")
            bible.write_text(json.dumps({"characters": [{"id": "c1", "visual": "red coat"}],
                                         "style_prompt": "cinematic"}))
            entry = {"index": 0, "prompt": "walking", "characters": ["unknown"],
                     "shot": "wide", "summary": "walk"}
            valid = {**entry, "characters": ["c1"]}
            with patch.object(scene_prompts, "request_json", side_effect=[
                {"scenes": [entry]}, {"scenes": [valid]}, {"scenes": [valid]}
            ]) as request:
                scene_prompts.create_scene_prompts("id-offline", timeline, bible, output, settings, object())
                scene_prompts.create_scene_prompts("id-offline", timeline, bible, output, settings, object())
                self.assertEqual(request.call_count, 2)
                settings["offline"] = {"scenes": {"seconds_per_image": 30}}
                scene_prompts.create_scene_prompts("id-offline", timeline, bible, output, settings, object())
            self.assertEqual(request.call_count, 3)
            scene = json.loads(output.read_text())["scenes"][0]
            self.assertIn("red coat", scene["prompt"])
            self.assertEqual(scene["characters"], ["c1"])


if __name__ == "__main__":
    unittest.main()
