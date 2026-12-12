import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class BenchTest(unittest.TestCase):
    def test_bench_dry_runs_do_not_load_models(self):
        for script in ("bench_tts.py", "bench_images.py"):
            result = subprocess.run([sys.executable, str(ROOT / "scripts" / script), "--dry-run"],
                                    text=True, capture_output=True, check=True)
            self.assertTrue(result.stdout.strip())


if __name__ == "__main__":
    unittest.main()
