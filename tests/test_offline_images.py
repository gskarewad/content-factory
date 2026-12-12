import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_scene_images import generate_scenes
from offline_config import load_offline


class SceneImagesTest(unittest.TestCase):
    def test_resume_only_regenerates_changed_scene(self):
        config = load_offline({})
        scenes = [{"index": 0, "prompt": "First"}, {"index": 1, "prompt": "Second"}]
        generator = MagicMock()
        generator.generate_to.side_effect = lambda prompt, size, seed, path: path.write_bytes(b"png")
        factory = MagicMock(return_value=generator)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generate_scenes("id-offline", scenes, ["landscape", "portrait"], config, root, factory)
            self.assertEqual(generator.generate_to.call_count, 4)
            self.assertEqual(generator.generate_to.call_args_list[0].args[2], 12345)
            self.assertEqual(generator.generate_to.call_args_list[1].args[2], 12345)
            generator.reset_mock()
            generate_scenes("id-offline", scenes, ["landscape", "portrait"], config, root, factory)
            generator.generate_to.assert_not_called()
            scenes[1]["prompt"] = "Changed"
            generate_scenes("id-offline", scenes, ["landscape", "portrait"], config, root, factory)
            self.assertEqual(generator.generate_to.call_count, 2)
            generator.close.assert_called_once()

    def test_closes_generator_on_error(self):
        generator = MagicMock()
        generator.generate_to.side_effect = RuntimeError("failure")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "failure"):
                generate_scenes("id-offline", [{"index": 0, "prompt": "Story"}], ["landscape"],
                                load_offline({}), Path(directory), lambda cfg: generator)
        generator.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
