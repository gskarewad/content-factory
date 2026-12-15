import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import upload_youtube
from upload_youtube import build_portrait_description, file_sha256, validate_short_uploads


class YouTubeShortsTest(unittest.TestCase):
    def test_landscape_required_for_pending_short(self):
        short = {"key": "portrait_short_1", "kind": "portrait"}
        with self.assertRaisesRegex(SystemExit, "landscape"):
            validate_short_uploads([short], {"uploads": {}}, False)
        validate_short_uploads([{"key": "landscape", "kind": "landscape"}, short], {"uploads": {}}, False)
        record = {"uploads": {"landscape": {"youtube_video_id": "abc"}}}
        validate_short_uploads([short], record, False)
        self.assertIn("https://www.youtube.com/watch?v=abc",
                      build_portrait_description("story", "https://www.youtube.com/watch?v=abc"))

    def test_changed_opening_short_is_not_silently_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "short-1.mp4"
            path.write_bytes(b"first")
            item = {"key": "portrait_short_1", "kind": "portrait", "file": path}
            record = {"uploads": {"portrait_short_1": {"youtube_video_id": "short",
                                                        "file_sha256": file_sha256(path)}}}
            validate_short_uploads([item], record, False)
            path.write_bytes(b"replacement")
            with self.assertRaisesRegex(SystemExit, "changed since upload"):
                validate_short_uploads([item], record, False)

    def test_upload_uses_new_landscape_url_and_resumes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video_dir = root / "data" / "video" / "test"
            portrait = video_dir / "portrait"
            portrait.mkdir(parents=True)
            (video_dir / "landscape.mp4").write_bytes(b"landscape")
            (portrait / "short-1.mp4").write_bytes(b"short")
            (portrait / "manifest.json").write_text(json.dumps({
                "parts": [{"part_number": 1, "filename": "short-1.mp4"}]
            }))
            argv = ["upload_youtube.py", "--video-id", "test", "--no-schedule-shorts"]
            channel = {"id": "channel", "title": "test"}
            with patch.object(upload_youtube, "ROOT", root), \
                 patch.object(upload_youtube, "SETTINGS_FILE", root / "settings.json"), \
                 patch.object(sys, "argv", argv), \
                 patch.object(upload_youtube, "load_credentials"), \
                 patch.object(upload_youtube, "build"), \
                 patch.object(upload_youtube, "get_authorized_channel", return_value=channel), \
                 patch.object(upload_youtube, "print_channel_info"), \
                 patch.object(upload_youtube, "verify_expected_channel"), \
                 patch.object(upload_youtube, "load_story_title", return_value="Story"), \
                 patch.object(upload_youtube, "load_english_title", return_value="English story") as english, \
                 patch.object(upload_youtube, "load_refined_description_excerpt", return_value="Excerpt"), \
                 patch.object(upload_youtube, "resumable_upload", side_effect=["full-id", "short-id"]) as upload:
                upload_youtube.main()
                self.assertEqual(upload.call_count, 2)
                self.assertEqual(upload.call_args_list[0].kwargs["title"], "Story | English story")
                self.assertEqual(upload.call_args_list[1].kwargs["title"], "Story | English story | Part 1")
                self.assertIn("https://www.youtube.com/watch?v=full-id",
                              upload.call_args_list[1].kwargs["description"])
                upload_youtube.main()
                self.assertEqual(upload.call_count, 2)
                self.assertEqual(english.call_count, 1)
                record = json.loads((video_dir / "youtube-upload.json").read_text())
                self.assertEqual(record["uploads"]["portrait_short_1"]["file_sha256"],
                                 file_sha256(portrait / "short-1.mp4"))

    def test_explicit_title_is_used_without_translation_for_upload_and_dry_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video_dir = root / "data" / "video" / "test"
            portrait = video_dir / "portrait"
            portrait.mkdir(parents=True)
            (video_dir / "landscape.mp4").write_bytes(b"landscape")
            (portrait / "short-1.mp4").write_bytes(b"short")
            (portrait / "manifest.json").write_text(json.dumps({
                "parts": [{"part_number": 1, "filename": "short-1.mp4"}]
            }))
            argv = ["upload_youtube.py", "--video-id", "test", "--no-schedule-shorts",
                    "--title", "माझी कथा | My Story"]
            channel = {"id": "channel", "title": "test"}
            with patch.object(upload_youtube, "ROOT", root), \
                 patch.object(upload_youtube, "SETTINGS_FILE", root / "settings.json"), \
                 patch.object(sys, "argv", argv + ["--dry-run"]), \
                 patch.object(upload_youtube, "load_credentials"), \
                 patch.object(upload_youtube, "build"), \
                 patch.object(upload_youtube, "get_authorized_channel", return_value=channel), \
                 patch.object(upload_youtube, "print_channel_info"), \
                 patch.object(upload_youtube, "verify_expected_channel"), \
                 patch.object(upload_youtube, "load_english_title") as english, \
                 patch.object(upload_youtube, "load_refined_description_excerpt", return_value="Excerpt"), \
                 patch.object(upload_youtube, "resumable_upload", side_effect=["full-id", "short-id"]) as upload:
                upload_youtube.main()
                upload.assert_not_called()
                with patch.object(sys, "argv", argv):
                    upload_youtube.main()
                english.assert_not_called()
                self.assertEqual(upload.call_args_list[0].kwargs["title"], "माझी कथा | My Story")
                self.assertEqual(upload.call_args_list[1].kwargs["title"], "माझी कथा | My Story | Part 1")
                record = json.loads((video_dir / "youtube-upload.json").read_text())
                self.assertNotIn("english_title", record)


if __name__ == "__main__":
    unittest.main()
