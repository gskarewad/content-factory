import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "copilot_telegram_bot.py"
SPEC = importlib.util.spec_from_file_location("copilot_telegram_bot", SCRIPT)
BOT = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(BOT)

PIPELINE_SPEC = importlib.util.spec_from_file_location(
    "telegram_pipeline_jobs", SCRIPT.with_name("telegram_pipeline_jobs.py")
)
PIPELINE = importlib.util.module_from_spec(PIPELINE_SPEC)
assert PIPELINE_SPEC.loader is not None
PIPELINE_SPEC.loader.exec_module(PIPELINE)


class TelegramBotPathTest(unittest.TestCase):
    def test_bootstrap_requires_token_without_user_id(self):
        with patch.dict(
            os.environ,
            {
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_ALLOWED_USER_IDS": "",
                "TELEGRAM_BOOTSTRAP_ID_DISCOVERY": "1",
            },
            clear=True,
        ):
            bot = BOT.CopilotTelegramBot()

        self.assertTrue(bot.bootstrap_ids)
        self.assertEqual(bot.allowed_users, set())

    def test_resolves_relative_file_inside_allowed_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            media = root / "output" / "video.mp4"
            media.parent.mkdir()
            media.write_bytes(b"video")

            resolved = BOT.resolve_send_path("output/video.mp4", (root,))

            self.assertEqual(resolved, media)

    def test_rejects_path_outside_allowed_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / "repository"
            root.mkdir()
            outside = base / "outside.mp4"
            outside.write_bytes(b"video")

            with self.assertRaisesRegex(ValueError, "outside"):
                BOT.resolve_send_path(str(outside), (root,))

    def test_rejects_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "does not exist"):
                BOT.resolve_send_path("missing.mp4", (Path(directory).resolve(),))

    def test_extracts_file_markers_and_preserves_message(self):
        response = "Finished rendering.\nTELEGRAM_FILE: output/final.mp4\nDetails below."

        marked_files = BOT.FILE_MARKER.findall(response)
        cleaned = BOT.FILE_MARKER.sub("", response).strip()

        self.assertEqual(marked_files, ["output/final.mp4"])
        self.assertEqual(cleaned, "Finished rendering.\n\nDetails below.")

    def test_recent_media_files_are_newest_first(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            older = root / "older.mp4"
            newer = root / "newer.png"
            ignored = root / "notes.txt"
            older.write_bytes(b"older")
            newer.write_bytes(b"newer")
            ignored.write_text("notes")
            now = time.time()
            os.utime(older, (now - 10, now - 10))
            os.utime(newer, (now, now))

            files = BOT.recent_media_files((root,))

            self.assertEqual(files, [newer, older])

    def test_state_preserves_and_switches_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            state = BOT.State(Path(directory) / "state.json")
            first = state.session_id(42)
            second = state.new_session(42)
            sessions = state.sessions(42)

            self.assertEqual(state.session_id(42), second)
            self.assertTrue(state.select_session(42, first))
            self.assertEqual(state.session_id(42), first)
            self.assertEqual([item["id"] for item in sessions], [first, second])

    def test_history_is_saved_per_session(self):
        with tempfile.TemporaryDirectory() as directory:
            state = BOT.State(Path(directory) / "state.json")
            first = state.session_id(42)
            state.append_history(42, "you", "Make the first video")
            state.append_history(42, "copilot", "I started the first video.")
            second = state.new_session(42)
            state.append_history(42, "you", "Create a story")

            self.assertEqual(len(state.history(42, first)), 2)
            self.assertEqual(state.history(42, first)[0]["text"], "Make the first video")
            self.assertEqual(len(state.history(42, second)), 1)
            self.assertEqual(state.history(42, second)[0]["text"], "Create a story")

    def test_pipeline_sources_are_flow_specific(self):
        url = "https://www.youtube.com/watch?v=abc"

        self.assertEqual(PIPELINE.validate_pipeline_source("online", url), url)
        self.assertEqual(
            PIPELINE.validate_pipeline_source("character", "A brave Marathi explorer"),
            "A brave Marathi explorer",
        )
        with self.assertRaisesRegex(PIPELINE.PipelineError, "YouTube URL"):
            PIPELINE.validate_pipeline_source("offline", "not a URL")
        with self.assertRaisesRegex(PIPELINE.PipelineError, "story premise"):
            PIPELINE.validate_pipeline_source("character", url)

    def test_pipeline_progress_uses_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jobs = root / "data" / "jobs"
            jobs.mkdir(parents=True)
            manifest = jobs / "video.json"
            manifest.write_text(
                '{"flow":"offline","url":"https://youtu.be/test","status":"running",'
                '"stages":{"transcription":{"status":"completed"},'
                '"translation":{"status":"running"}}}'
            )
            manager = PIPELINE.PipelineJobs(root, root / "pipelines.json")
            run = {
                "id": "run123",
                "chat_id": 42,
                "flow": "offline",
                "source": "https://youtu.be/test",
                "pid": 0,
                "started_at": 1,
                "last_notification": "",
                "manifest": None,
            }

            details = manager.details(run)

            self.assertEqual(details["status"], "running")
            self.assertEqual(details["completed"], 1)
            self.assertEqual(details["total"], 12)
            self.assertEqual(run["manifest"], str(manifest))

    def test_dead_pid_reconciles_stale_running_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jobs = root / "data" / "jobs"
            jobs.mkdir(parents=True)
            manifest = jobs / "video.json"
            manifest.write_text(
                '{"flow":"offline","url":"https://youtu.be/test","status":"running",'
                '"stages":{"transcription":{"status":"running"}}}'
            )
            manager = PIPELINE.PipelineJobs(root, root / "pipelines.json")
            run = {
                "id": "run123",
                "chat_id": 42,
                "flow": "offline",
                "source": "https://youtu.be/test",
                "pid": 99999999,
                "started_at": 1,
                "manifest": str(manifest),
            }

            self.assertEqual(manager.details(run)["status"], "interrupted")

    def test_discovers_jobs_created_outside_telegram(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jobs = root / "data" / "jobs"
            jobs.mkdir(parents=True)
            (jobs / "outside-job.json").write_text(
                '{"flow":"offline","url":"https://youtu.be/test",'
                '"status":"running","stages":{}}'
            )
            manager = PIPELINE.PipelineJobs(root, root / "pipelines.json")

            runs = manager.discover_repository_jobs(42)

            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["flow"], "offline")
            self.assertTrue(runs[0]["discovered"])
            self.assertEqual(manager.discover_repository_jobs(42), runs)

    def test_session_templates_pin_and_archive_are_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            state = BOT.State(Path(directory) / "state.json")
            first = state.session_id(42)
            state.set_template(42, "character", {"target_minutes": 45, "hero_clips": 2})
            state.update_session(42, first, pinned=True, name="Featured story")

            self.assertEqual(
                state.template(42, "character"),
                {"target_minutes": 45, "hero_clips": 2},
            )
            self.assertTrue(state.visible_sessions(42)[0]["pinned"])

            state.update_session(42, first, archived=True)
            self.assertEqual(state.visible_sessions(42), [])

    def test_media_filter_supports_kind_and_query(self):
        files = [
            Path("/tmp/final-video.mp4"),
            Path("/tmp/thumb.png"),
            Path("/tmp/narration.wav"),
        ]

        self.assertEqual(BOT.filter_media_files(files, kind="video"), [files[0]])
        self.assertEqual(BOT.filter_media_files(files, query="thumb"), [files[1]])

    def test_remote_sessions_are_normalized_for_telegram(self):
        bot = object.__new__(BOT.CopilotTelegramBot)
        bot.copilot = "/usr/bin/copilot"
        bot.repository = Path("/tmp/content-factory")
        bot.session_timeout = 120
        completed = type(
            "Completed",
            (),
            {"returncode": 0, "stdout": '{"sessions":[{"taskId":"task-123",'
            '"name":"Cloud work","createdAt":"2026-12-31T19:00:00Z",'
            '"modifiedAt":"2026-12-31T20:00:00Z","repository":"gskarewad/content-factory",'
            '"branch":"master"}]}', "stderr": ""},
        )()
        with patch("subprocess.run", return_value=completed) as run:
            sessions = bot._remote_sessions()

        self.assertEqual(sessions[0]["id"], "remote:task-123")
        self.assertEqual(sessions[0]["resume_id"], "task-123")
        self.assertEqual(sessions[0]["source"], "remote")
        self.assertIn("--remote", run.call_args.args[0])

    def test_remote_session_uses_resume_instead_of_local_session_id(self):
        bot = object.__new__(BOT.CopilotTelegramBot)
        bot.copilot = "/usr/bin/copilot"
        bot.repository = Path("/tmp/content-factory")
        command = bot._copilot_base_command(
            {"id": "remote:task-123", "source": "remote", "resume_id": "task-123"},
            "show the last two messages",
        )

        self.assertIn("--resume=task-123", command)
        self.assertNotIn("--session-id", command)

    def test_visible_sessions_accept_cloud_iso_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            state = BOT.State(Path(directory) / "state.json")
            state.session_id(42)
            chat = state.data["chats"]["42"]
            chat["sessions"][0]["created_at"] = "2026-12-30T19:00:00Z"
            chat["sessions"].append(
                {
                    "id": "remote:task-123",
                    "source": "remote",
                    "name": "Cloud work",
                    "created_at": "2026-12-31T19:00:00Z",
                    "modified_at": "2026-12-31T20:00:00Z",
                }
            )

            sessions = state.visible_sessions(42)

            self.assertEqual(sessions[0]["id"], "remote:task-123")

    def test_pending_rename_action_survives_state_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            state = BOT.State(path)
            state.set_pending_action(42, "rename:session-123")

            reloaded = BOT.State(path)

            self.assertEqual(reloaded.pop_pending_action(42), "rename:session-123")
            self.assertEqual(reloaded.pop_pending_action(42), "")

    def test_cloud_sync_preserves_custom_session_name(self):
        with tempfile.TemporaryDirectory() as directory:
            state = BOT.State(Path(directory) / "state.json")
            state.session_id(42)
            state.data["chats"]["42"]["sessions"].append(
                {
                    "id": "remote:task-123",
                    "source": "remote",
                    "resume_id": "task-123",
                    "name": "My renamed chat",
                    "custom_name": True,
                }
            )
            bot = object.__new__(BOT.CopilotTelegramBot)
            bot.state = state
            bot._remote_sessions = lambda: [
                {
                    "id": "remote:task-123",
                    "source": "remote",
                    "resume_id": "task-123",
                    "name": "Original cloud title",
                    "modified_at": "2026-12-31T20:00:00Z",
                }
            ]

            bot._sync_remote_sessions(42)

            self.assertEqual(
                state.session(42, "remote:task-123")["name"],
                "My renamed chat",
            )


if __name__ == "__main__":
    unittest.main()
