import json
import os
import runpy
import shutil
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import common
import run_pipeline


def models(index):
    return {key: f"{key}-{index}" for key in ("translation", "refinement", "tts", "tts_lite")}


class ModelRotationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.jobs = self.root / "data" / "jobs"
        self.jobs.mkdir(parents=True)
        (self.root / "config").mkdir()
        self.state = self.root / "config" / "model-rotation.json"
        self.state.write_text('{"next": 0}')
        self.settings = {"models": {str(i): models(i) for i in range(3)}}
        self.root_patch = patch.object(run_pipeline, "ROOT", self.root)
        self.jobs_patch = patch.object(run_pipeline, "JOBS", self.jobs)
        self.root_patch.start()
        self.jobs_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.addCleanup(self.jobs_patch.stop)

    def assign(self, video):
        job = {"url": video, "stages": {}}
        run_pipeline.assign_models(job, self.jobs / f"{video}.json", self.settings)
        return job

    def test_rotates_new_jobs_and_reuses_saved_snapshot_on_resume(self):
        first = self.assign("one")
        self.assertEqual(first["model_set"], {"index": 0, "models": models(0)})
        self.assertEqual(self.assign("two")["model_set"]["index"], 1)
        self.settings["models"]["0"] = models("changed")
        self.assertEqual(self.assign("one")["model_set"], first["model_set"])
        self.assertEqual(self.assign("three")["model_set"]["index"], 2)
        self.assertEqual(self.assign("four")["model_set"]["index"], 0)
        self.assertEqual(json.loads(self.state.read_text())["next"], 1)

    def test_legacy_job_uses_set_zero_without_advancing(self):
        (self.jobs / "old.json").write_text('{"status": "failed"}')
        self.assertEqual(self.assign("old")["model_set"], {"index": 0, "models": models(0)})
        self.assertEqual(json.loads(self.state.read_text())["next"], 0)

    def test_simultaneous_new_jobs_receive_distinct_sets(self):
        with ThreadPoolExecutor(max_workers=3) as executor:
            jobs = list(executor.map(self.assign, ("a", "b", "c")))
        self.assertEqual(sorted(job["model_set"]["index"] for job in jobs), [0, 1, 2])
        self.assertEqual(json.loads(self.state.read_text())["next"], 0)

    def test_invalid_state_or_model_does_not_advance(self):
        self.state.write_text('{"next": 3}')
        with self.assertRaisesRegex(ValueError, "Invalid next model set"):
            self.assign("bad")
        self.assertFalse((self.jobs / "bad.json").exists())
        self.state.write_text('{"next": 1}')
        del self.settings["models"]["1"]["tts"]
        with self.assertRaisesRegex(ValueError, "Model set"):
            self.assign("bad")
        self.assertEqual(json.loads(self.state.read_text())["next"], 1)

    def test_stages_receive_snapshot_and_standalone_uses_zero(self):
        job = self.assign("one")
        job["model_set"]["models"] = models(2)
        job_path = self.jobs / "one.json"
        output = self.root / "env.json"
        command = [sys.executable, "-c",
                   "import os, pathlib, sys; pathlib.Path(sys.argv[1]).write_text(os.environ['PIPELINE_MODELS_JSON'])",
                   str(output)]
        run_pipeline.run_command(command, "test", job, job_path)
        self.assertEqual(json.loads(output.read_text()), models(2))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(common.resolve_model_settings(self.settings)["models"], models(0))
        with patch.dict(os.environ, {"PIPELINE_MODELS_JSON": output.read_text()}):
            self.assertEqual(common.resolve_model_settings(self.settings)["models"], models(2))

    def test_text_stages_use_pipeline_snapshot(self):
        source_root = Path(__file__).resolve().parents[1]
        (self.root / "scripts").mkdir()
        (self.root / "config" / "settings.json").write_text(json.dumps(self.settings))
        client = MagicMock()
        client.models.generate_content.return_value.text = "result"
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "PIPELINE_MODELS_JSON": json.dumps(models(2))}), \
             patch("google.genai.Client", return_value=client):
            for name, function, expected in (
                ("translate.py", "translate_batch", "translation-2"),
                ("refine_marathi.py", "refine_batch", "refinement-2"),
            ):
                script = self.root / "scripts" / name
                shutil.copyfile(source_root / "scripts" / name, script)
                namespace = runpy.run_path(str(script))
                self.assertEqual(namespace[function]("text", 1, 1), "result")
                self.assertEqual(client.models.generate_content.call_args.kwargs["model"], expected)

    def test_main_saves_and_reuses_selection_after_stage_failure(self):
        settings_file = self.root / "config" / "settings.json"
        settings_file.write_text(json.dumps(self.settings))
        selections = []

        def command(argv, stage, job, job_path):
            if stage == "download":
                job["stages"]["download"] = {"status": "completed"}
                run_pipeline.save_job(job, job_path)
                return "video", "input/story.wav"
            selections.append(job["model_set"])
            raise RuntimeError("stage failed")

        with patch.object(run_pipeline, "run_command", side_effect=command), \
             patch.object(sys, "argv", ["run_pipeline.py", "https://example.com/video"]):
            with self.assertRaisesRegex(RuntimeError, "stage failed"):
                run_pipeline.main()
            self.settings["models"]["0"] = models("changed")
            settings_file.write_text(json.dumps(self.settings))
            with self.assertRaisesRegex(RuntimeError, "stage failed"):
                run_pipeline.main()
        self.assertEqual(selections, [{"index": 0, "models": models(0)}] * 2)
        self.assertEqual(json.loads(self.state.read_text())["next"], 1)

    def test_pipeline_passes_optional_title_to_uploader(self):
        self.settings["output"] = {"formats": []}
        self.settings["youtube"] = {"auto_upload": True}
        (self.root / "config" / "settings.json").write_text(json.dumps(self.settings))
        metadata = self.root / "data" / "images" / "video" / "story_metadata.json"
        metadata.parent.mkdir(parents=True)
        metadata.write_text(json.dumps({"marathi_title": "कथा"}))
        upload_commands = []

        def command(argv, stage, job, job_path):
            if stage == "download":
                job["stages"]["download"] = {"status": "completed"}
                return "video", "input/story.wav"
            if stage == "youtube_upload":
                upload_commands.append(argv)

        with patch.object(run_pipeline, "exists", return_value=True), \
             patch.object(run_pipeline, "run_command", side_effect=command):
            for args in (["--title", "My chosen title"], []):
                with patch.object(sys, "argv", ["run_pipeline.py", "https://example.com/video"] + args):
                    run_pipeline.main()

        self.assertEqual(upload_commands[0][-2:], ["--title", "My chosen title"])
        self.assertEqual(upload_commands[1][-2:], ["--video-id", "video"])


if __name__ == "__main__":
    unittest.main()
