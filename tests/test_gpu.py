import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import gpu


class GpuTest(unittest.TestCase):
    def test_preflight_reports_memory_and_processes(self):
        with patch.object(gpu, "free_vram_gb", return_value=2), \
             patch.object(gpu, "_nvidia_smi", return_value="42, other-job, 20000 MiB"):
            with self.assertRaisesRegex(RuntimeError, "42, other-job"):
                gpu.assert_free_vram(20)

    def test_no_gpu_requires_explicit_bypass(self):
        with patch.object(gpu, "free_vram_gb", side_effect=RuntimeError("unavailable")), \
             patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                gpu.assert_free_vram(20)
            with patch.dict(os.environ, {"OFFLINE_ALLOW_NO_GPU": "1"}):
                gpu.assert_free_vram(20)

    def test_lock_excludes_another_process(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gpu.lock"
            command = (
                "import fcntl,sys; f=open(sys.argv[1], 'a'); "
                "fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)"
            )
            with gpu.gpu_lock(path):
                result = subprocess.run([sys.executable, "-c", command, str(path)], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
            result = subprocess.run([sys.executable, "-c", command, str(path)], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
