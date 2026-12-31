import json
import shutil
import sys
import unittest
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from hero_video import clip_matches, generate_heroes, hero_signature
from run_story_pipeline import ApprovalRequired, _execute, _require_approval, dry_run_plan
from story_approvals import approve, is_approved
from story_script import generate_story, story_id, validate_chapter
from story_editor import review_story, validate_review
from story_subtitles import translate_timeline, srt_time
from story_trailer import plan_trailer_scenes


class StoryPipelineTest(unittest.TestCase):
    def setUp(self):
        self.root = ROOT / "data" / f"test-story-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_story_id_and_chapter_validation(self):
        identifier = story_id("एक गाव आणि एक रहस्य", 30)
        self.assertTrue(identifier.startswith("story-"))
        self.assertTrue(identifier.endswith("-offline"))
        self.assertEqual(identifier, story_id("एक गाव आणि एक रहस्य", 30))
        with self.assertRaises(ValueError):
            validate_chapter({"index": 0, "title_mr": "", "mr": "hello", "hi": "hello"}, 0)
        with self.assertRaises(ValueError):
            story_id("एक गाव आणि एक रहस्य", 61)

    def test_script_generation_resumes_completed_chapters(self):
        marathi = "तो गावात चालत गेला आणि जुन्या मंदिराजवळ एक रहस्य शोधून काढले. " * 38
        hindi = "वह गाँव में चला और पुराने मंदिर के पास एक रहस्य खोजने लगा। " * 30
        calls = []

        def fake_request(_client, _model, prompt):
            calls.append(prompt)
            if len(calls) == 1:
                return {"outline": [
                {"index": index + 1, "title_mr": f"प्रकरण {index + 1}", "title_hi": f"अध्याय {index + 1}",
                     "summary_mr": "मराठी सारांश", "visual_summary": "A village mystery"}
                    for index in range(10)
                ]}
            index = len(calls) - 2
            return {"index": index, "title_mr": f"प्रकरण {index}", "title_hi": f"अध्याय {index}",
                    "mr": marathi, "hi": hindi, "summary_mr": "मराठी सारांश",
                    "visual_summary": "A village mystery"}

        with patch("story_script.request_json", side_effect=fake_request):
            first = generate_story("एक हरवलेले मंदिर", "story-test-offline", 30, self.root,
                                   object(), "fake-model")
            completed_calls = len(calls)
            second = generate_story("एक हरवलेले मंदिर", "story-test-offline", 30, self.root,
                                    object(), "fake-model")
        self.assertEqual(len(first["chapters"]), 10)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), completed_calls)
        progress = json.loads((self.root / "script-progress.json").read_text(encoding="utf-8"))
        self.assertEqual(len(progress["chapters"]), 10)
        self.assertEqual([item["index"] for item in progress["outline"]], list(range(10)))

    def test_hindi_subtitles_preserve_actual_timeline(self):
        timeline = {
            "total_seconds": 3.0,
            "utterances": [
                {"index": 0, "text": "तो आला.", "start": 0.01, "end": 1.25},
                {"index": 1, "text": "गाव शांत होते.", "start": 1.25, "end": 2.9},
            ],
        }
        timeline_path = self.root / "timeline.json"
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")

        def fake_request(_client, _model, _prompt):
            return {"items": [{"index": 0, "text": "वह आया।"},
                              {"index": 1, "text": "गाँव शांत था।"}]}

        output = self.root / "hi.srt"
        with patch("story_subtitles.request_json", side_effect=fake_request):
            items = translate_timeline(timeline_path, output, object(), "fake-model")
        self.assertEqual(items[0]["start"], 0.01)
        self.assertIn("00:00:00,010 --> 00:00:01,250", output.read_text(encoding="utf-8"))
        self.assertEqual(srt_time(3661.007), "01:01:01,007")
        with patch("story_subtitles.request_json", return_value={
                "items": [{"index": 0, "text": "english only"},
                          {"index": 1, "text": "still english"}]}):
            with self.assertRaisesRegex(RuntimeError, "Devanagari"):
                translate_timeline(timeline_path, self.root / "bad.srt", object(), "fake-model")

    def test_hero_signatures_and_resume_sidecars(self):
        image = self.root / "scene-0001.png"
        image.write_bytes(b"png")
        scenes = [{"index": 0, "prompt": "a storm", "hero": True}]
        cfg = {"seed": 7, "width": 512, "height": 320, "frames": 17, "fps": 8, "steps": 8}
        factories = []

        class Pipe:
            pass

        def factory(_cfg):
            factories.append(True)
            return Pipe()

        def fake_generate(_pipe, _image, _signature, output):
            output.write_bytes(b"mp4")

        with patch("hero_video.gpu_preflight"), \
                patch("hero_video.generate_one", side_effect=fake_generate):
            manifest = generate_heroes(scenes, self.root, self.root / "clips", cfg, 4, factory)
            generate_heroes(scenes, self.root, self.root / "clips", cfg, 4, factory)
            stale = self.root / "clips" / "scene-0009.mp4"
            stale.write_bytes(b"stale")
            generate_heroes(scenes, self.root, self.root / "clips", cfg, 4, factory)
        clip = self.root / "clips" / "scene-0001.mp4"
        signature = hero_signature(scenes[0], image, cfg)
        self.assertTrue(clip_matches(clip, clip.with_suffix(".json"), signature))
        self.assertEqual(len(factories), 1)
        self.assertIn("license_warning", manifest)
        self.assertFalse(stale.exists())

    def test_trailer_plan_covers_exact_audio_duration(self):
        scenes = [{"index": 2}, {"index": 4}, {"index": 9}]
        plan = plan_trailer_scenes([2, 4, 9], scenes, 30)
        self.assertEqual(plan[0]["start"], 0)
        self.assertEqual(plan[-1]["end"], 30)
        self.assertAlmostEqual(sum(item["end"] - item["start"] for item in plan), 30)
        with self.assertRaises(ValueError):
            plan_trailer_scenes([2], scenes, 61)

    def test_dry_run_and_approval_are_explicit(self):
        plan = dry_run_plan("story-abc-offline", 30, 4)
        self.assertEqual(plan["approval_gates"], ["script", "references"])
        artifact = self.root / "script.txt"
        artifact.write_text("review me", encoding="utf-8")
        marker = self.root / "approved.json"
        job, job_path = {"approvals": {}}, self.root / "job.json"
        with self.assertRaises(ApprovalRequired):
            _require_approval("script", [artifact], marker, set(), job, job_path)
        _require_approval("script", [artifact], marker, {"script"}, job, job_path)
        self.assertTrue(is_approved("script", [artifact], marker))
        artifact.write_text("manual edit", encoding="utf-8")
        self.assertFalse(is_approved("script", [artifact], marker))

    def test_failed_stage_is_not_skipped_when_output_exists(self):
        source, output = self.root / "input", self.root / "output"
        source.write_text("input", encoding="utf-8")
        output.write_text("existing", encoding="utf-8")
        job_path = self.root / "job.json"
        from offline_config import stage_signature
        signature = stage_signature("test", {}, [source])
        job = {"stages": {"test": {"status": "failed", "signature": signature}}}
        with patch("run_story_pipeline.subprocess.run", return_value=type(
                "Completed", (), {"returncode": 0})()) as run:
            _execute(job, job_path, {}, "test", ["command"], [output], [source], {})
        run.assert_called_once()

    def test_editorial_review_is_cached_and_validated(self):
        story_path = self.root / "story.json"
        output_path = self.root / "editorial-review.json"
        story_path.write_text(json.dumps({
            "id": "story-test-offline", "premise": "एक कथा", "target_minutes": 30,
            "model": "fake-model", "signature": "story-signature",
            "chapters": [],
        }, ensure_ascii=False), encoding="utf-8")
        review = {
            "overall": "pass",
            "strengths": ["Clear protagonist"],
            "issues": [],
            "revision_plan": ["Keep the approved ending"],
            "continuity": {
                "character_arcs": ["The protagonist changes"],
                "open_threads": ["The final question is resolved"],
                "risks": ["Check scene geography"],
            },
            "marathi_language": {"status": "pass", "notes": ["Natural spoken Marathi"]},
        }
        with patch("story_editor.request_json", return_value=review) as request:
            first = review_story(story_path, output_path, object(), "fake-model", 30)
            second = review_story(story_path, output_path, object(), "fake-model", 30)
        self.assertEqual(first, second)
        request.assert_called_once()
        self.assertEqual(validate_review(first)["overall"], "pass")

if __name__ == "__main__":
    unittest.main()
