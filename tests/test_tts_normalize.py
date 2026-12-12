import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from tts_normalize import normalize


class TtsNormalizeTest(unittest.TestCase):
    def test_numbers_are_sent_to_marathi_converter(self):
        module = types.ModuleType("num_to_words")
        module.num_to_word = lambda number, lang: f"[{lang}:{number}]"
        with patch.dict(sys.modules, {"num_to_words": module}):
            self.assertEqual(normalize(" १२ आणि 34 https://example.com 🙂"), "[mr:12] आणि [mr:34]")
            with self.assertRaisesRegex(ValueError, "999999"):
                normalize("999999")


if __name__ == "__main__":
    unittest.main()
