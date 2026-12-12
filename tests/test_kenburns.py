import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from kenburns import build_zoompan_filter, group_batches, merge_offsets, motion_for, plan_clips
from offline_config import load_offline


class KenBurnsTest(unittest.TestCase):
    def test_overlaps_preserve_total_frames_even_in_batches(self):
        rng = random.Random(42)
        for count in range(1, 50):
            boundaries = [0]
            for _ in range(count):
                boundaries.append(boundaries[-1] + rng.randint(40, 1000))
            clips = plan_clips(boundaries, boundaries[-1], 24)
            lengths = [clip["frames"] for clip in clips]
            while len(lengths) > 1:
                lengths = [merge_offsets(batch, 24, 30)[1] for batch in group_batches(lengths, 8)]
            self.assertEqual(lengths[0], boundaries[-1])

    def test_transitions_center_on_boundary(self):
        clips = plan_clips([0, 100, 200], 200, 24)
        offsets, frames = merge_offsets([item["frames"] for item in clips], 24, 30)
        self.assertEqual(offsets, [88 / 30])
        self.assertEqual(frames, 200)

    def test_filters_for_all_motions(self):
        cfg = load_offline({})["render"]
        for index in range(4):
            result = build_zoompan_filter(854, 480, 300, 30, motion_for(index), 1.1, cfg)
            self.assertIn("zoompan=", result)
            self.assertIn("s=854x480:fps=30", result)
            self.assertNotIn("NaN", result)

    def test_rejects_too_short_scene(self):
        with self.assertRaises(ValueError):
            plan_clips([0, 20, 100], 100, 24)


if __name__ == "__main__":
    unittest.main()
