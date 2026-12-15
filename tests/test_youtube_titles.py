import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import upload_youtube


class YouTubeTitleTest(unittest.TestCase):
    def test_bilingual_titles_fit_limit_and_keep_part_suffix(self):
        marathi = "एक सुंदर आणि रंजक कथा " * 8
        english = "A beautiful and fascinating story " * 8
        for suffix in ("", " | Part 2"):
            result = upload_youtube.bilingual_title(marathi, english, suffix)
            self.assertLessEqual(len(result), 100)
            parts = result.removesuffix(suffix).split(" | ") if suffix else result.split(" | ")
            self.assertEqual(len(parts), 2)
            self.assertTrue(parts[0].startswith("एक"))
            self.assertTrue(parts[1].startswith("A beautiful"))
            self.assertLessEqual(abs(len(parts[0]) - len(parts[1])), 20)
            self.assertTrue(result.endswith(suffix))

    def test_short_language_gives_unused_space_to_other(self):
        result = upload_youtube.bilingual_title("कथा", "A" * 70)
        self.assertEqual(result, "कथा | " + "A" * 70)
        self.assertEqual(upload_youtube.bilingual_title("<कथा>", "<Story>"), "कथा | Story")
        with self.assertRaises(ValueError):
            upload_youtube.bilingual_title("", "Story")

    def test_translation_is_cached_only_for_original_title_and_not_dry_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            metadata = root / "data" / "images" / "id" / "story_metadata.json"
            metadata.parent.mkdir(parents=True)
            metadata.write_text(json.dumps({"marathi_title": "कथा", "other": "keep"}), encoding="utf-8")
            settings = {"models": {"translation": "translation-model"}}
            with patch.object(upload_youtube, "ROOT", root), \
                 patch.object(upload_youtube, "translate_title", return_value="Story") as translate:
                self.assertEqual(upload_youtube.load_english_title("id", "कथा", settings, True), "Story")
                self.assertNotIn("english_title", json.loads(metadata.read_text()))
                self.assertEqual(upload_youtube.load_english_title("id", "कथा", settings, False), "Story")
                data = json.loads(metadata.read_text())
                self.assertEqual((data["english_title"], data["english_title_source"], data["other"]),
                                 ("Story", "कथा", "keep"))
                self.assertEqual(upload_youtube.load_english_title("id", "कथा", settings, False), "Story")
                self.assertEqual(translate.call_count, 2)
                upload_youtube.load_english_title("id", "दुसरी कथा", settings, False)
                self.assertEqual(json.loads(metadata.read_text()), data)
                data["marathi_title"] = "दुसरी कथा"
                metadata.write_text(json.dumps(data), encoding="utf-8")
                upload_youtube.load_english_title("id", "दुसरी कथा", settings, False)
                self.assertEqual(translate.call_count, 4)

    def test_missing_model_fails_explicitly(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(upload_youtube, "ROOT", Path(directory)):
                with self.assertRaisesRegex(RuntimeError, "models.translation"):
                    upload_youtube.load_english_title("id", "कथा", {}, False)

    def test_empty_explicit_title_is_rejected(self):
        for title in ("", "  ", "< >"):
            with self.subTest(title=title), self.assertRaisesRegex(SystemExit, "--title must not be empty"):
                upload_youtube.load_story_title("id", title)

    def test_translation_keeps_gemini_client_open_during_request(self):
        from google.genai.models import Models

        def generate_content(models, **kwargs):
            self.assertFalse(models._api_client._httpx_client.is_closed)
            return Mock(text='{"english_title": "The Story"}')

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), \
             patch("dotenv.load_dotenv"), \
             patch.object(Models, "generate_content", autospec=True, side_effect=generate_content):
            self.assertEqual(upload_youtube.translate_title("कथा", "model"), "The Story")

    def test_translation_rejects_bad_model_response(self):
        response = Mock(text='{"english_title": "The Story"}')
        client = MagicMock()
        client.__enter__.return_value = client
        client.models.generate_content.return_value = response
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), \
             patch("dotenv.load_dotenv"), patch("google.genai.Client", return_value=client):
            self.assertEqual(upload_youtube.translate_title("कथा", "model"), "The Story")
            response.text = '{"english_title": ""}'
            with self.assertRaisesRegex(RuntimeError, "empty English title"):
                upload_youtube.translate_title("कथा", "model")
            response.text = "not json"
            with self.assertRaisesRegex(RuntimeError, "invalid English title"):
                upload_youtube.translate_title("कथा", "model")


if __name__ == "__main__":
    unittest.main()
