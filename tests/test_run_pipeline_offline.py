import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_pipeline_offline
from generate_scene_images import image_signature
from offline_config import load_offline


class OfflineOrchestratorTest(unittest.TestCase):
    def test_stage_skips_only_matching_signature_and_existing_output(self):
        cfg = load_offline({})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output, job_path = root / "input", root / "output", root / "job.json"
            source.write_text("input")
            job = {"stages": {}}

            def run(command, stage, job, path):
                output.write_text("output")
                job["stages"][stage] = {"status": "completed"}

            with patch.object(run_pipeline_offline, "run_command", side_effect=run) as command:
                for value in (1, 1, 2):
                    run_pipeline_offline.run_stage(job, job_path, cfg, "test", [], [output], [source], {"value": value})
                self.assertEqual(command.call_count, 2)

    def test_missing_or_changed_image_sidecar_is_not_complete(self):
        cfg = load_offline({})["images"]
        scene = {"index": 0, "prompt": "A story"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scenes = root / "scenes.json"
            scenes.write_text(json.dumps({"scenes": [scene]}))
            image = root / "scenes" / "landscape" / "scene-0001.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"png")
            check = lambda: run_pipeline_offline._all_images_exist(scenes, root, ["landscape"], cfg)
            self.assertFalse(check())
            image.with_suffix(".json").write_text(json.dumps(image_signature(scene, "landscape", cfg)))
            self.assertTrue(check())
            scene["prompt"] = "Changed story"
            scenes.write_text(json.dumps({"scenes": [scene]}))
            self.assertFalse(check())

    def test_dry_run_does_not_launch_stages(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "run_pipeline_offline.py"
        result = subprocess.run([sys.executable, str(script), "https://example.com", "--dry-run"],
                                capture_output=True, text=True, check=True)
        self.assertIn("Gemini stages require internet", result.stdout)
        self.assertIn("scene_prompts", result.stdout)

    def test_does_not_force_overwrite_of_shared_text(self):
        cfg = load_offline({})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "in", root / "out"
            source.write_text("source")
            output.write_text("online output")
            with self.assertRaisesRegex(RuntimeError, "shared with the online flow"):
                run_pipeline_offline.run_stage(
                    {"stages": {}}, root / "job.json", cfg, "translation", [], [output], [source], {},
                    force=True, legacy=True,
                )
            self.assertEqual(output.read_text(), "online output")

    def test_end_to_end_and_scene_configuration_invalidation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jobs = root / "data" / "jobs"
            cfg = {"models": {"translation": "gemini-a", "refinement": "gemini-b"},
                   "output": {"formats": ["landscape", "portrait"], "speech_speed": 1.0},
                   "youtube": {"auto_upload": False}}
            calls = []

            def write(path, content="data"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")

            def command(argv, stage, job, job_path):
                calls.append(stage)
                job["stages"][stage] = {"status": "completed"}
                real_id, identifier = "abc", "abc-offline"
                audio = root / "input" / "story_abc.wav"
                images = root / "data" / "images" / identifier
                videos = root / "data" / "video" / identifier
                if stage == "download":
                    write(audio)
                    return real_id, str(audio)
                if stage == "transcription":
                    write(root / "data" / "transcripts" / "story_abc.txt")
                elif stage == "translation":
                    write(root / "data" / "translations" / "story_abc_marathi.txt")
                elif stage == "refinement":
                    write(root / "data" / "translations" / "story_abc_marathi_refined.txt")
                elif stage == "story_bible":
                    write(images / "story_metadata.json", '{"marathi_title":"कथा"}')
                elif stage == "tts":
                    write(root / "data" / "audio" / identifier / "marathi-full.wav")
                    write(root / "data" / "audio" / identifier / "timeline.json", '{"total_seconds":1}')
                elif stage == "scene_prompts":
                    duration = cfg.get("offline", {}).get("scenes", {}).get("seconds_per_image", 25)
                    write(images / "scenes.json", json.dumps({
                        "scenes": [{"index": 0, "prompt": f"scene {duration}", "start": 0, "end": 1}]
                    }))
                elif stage == "images":
                    scene = json.loads((images / "scenes.json").read_text())["scenes"][0]
                    image_cfg = load_offline(cfg)["images"]
                    for orientation in ("landscape", "portrait"):
                        image = images / "scenes" / orientation / "scene-0001.png"
                        write(image, "image")
                        write(image.with_suffix(".json"), json.dumps(image_signature(scene, orientation, image_cfg)))
                        write(images / f"{orientation}.png", "image")
                elif stage == "render":
                    write(videos / "landscape.mp4")
                elif stage == "render_portrait":
                    write(videos / "portrait" / "part-1.mp4")
                    mode = cfg["output"].get("portrait_mode", "opening")
                    write(videos / "portrait" / "manifest.json",
                          json.dumps({"portrait_mode": mode, "parts": [{"filename": "part-1.mp4"}]}))

            online_job = jobs / "abc.json"
            write(online_job, '{"online":"untouched"}')
            argv = ["run_pipeline_offline.py", "https://example.com/watch?v=abc"]
            with patch.object(run_pipeline_offline, "ROOT", root), \
                 patch.object(run_pipeline_offline, "JOBS", jobs), \
                 patch.object(run_pipeline_offline, "load_settings", side_effect=lambda: cfg), \
                 patch.object(run_pipeline_offline, "_warn_unverified_licenses"), \
                 patch.object(run_pipeline_offline, "run_command", side_effect=command), \
                 patch.object(sys, "argv", argv):
                run_pipeline_offline.main()
                self.assertEqual(json.loads((jobs / "abc-offline.json").read_text())["status"], "completed")
                calls.clear()
                run_pipeline_offline.main()
                self.assertEqual(calls, ["download", "verification", "verification_portrait"])
                calls.clear()
                cfg["offline"] = {"scenes": {"seconds_per_image": 30}}
                run_pipeline_offline.main()
                self.assertIn("scene_prompts", calls)
                self.assertIn("images", calls)
                self.assertNotIn("story_bible", calls)
                self.assertNotIn("tts", calls)
                self.assertEqual(online_job.read_text(), '{"online":"untouched"}')
                calls.clear()
                cfg["output"]["portrait_mode"] = "full"
                run_pipeline_offline.main()
                self.assertIn("render_portrait", calls)
                self.assertNotIn("render", calls)


if __name__ == "__main__":
    unittest.main()
