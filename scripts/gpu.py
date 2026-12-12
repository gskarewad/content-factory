"""GPU stage coordination and preflight checks."""

import fcntl
import gc
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _nvidia_smi(*args):
    return subprocess.run(
        ["nvidia-smi", *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def free_vram_gb() -> float:
    try:
        output = _nvidia_smi("--query-gpu=memory.free", "--format=csv,noheader,nounits")
        values = [float(line.strip()) / 1024 for line in output.splitlines() if line.strip()]
        if not values:
            raise RuntimeError("nvidia-smi returned no GPUs")
        return values[0]
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        raise RuntimeError(f"Cannot determine free GPU memory: {error}") from error


def assert_free_vram(min_gb: float) -> None:
    try:
        available = free_vram_gb()
    except RuntimeError:
        if os.environ.get("OFFLINE_ALLOW_NO_GPU") == "1":
            print("Warning: GPU preflight bypassed by OFFLINE_ALLOW_NO_GPU=1", file=sys.stderr)
            return
        raise
    if available < min_gb:
        try:
            processes = _nvidia_smi(
                "--query-compute-apps=pid,process_name,used_memory",
                "--format=csv,noheader",
            ) or "none reported"
        except (OSError, subprocess.CalledProcessError):
            processes = "unavailable"
        raise RuntimeError(
            f"GPU has {available:.2f} GiB free; {min_gb:.2f} GiB required. "
            f"GPU compute processes: {processes}"
        )


def release() -> None:
    """Release unused cached memory after callers drop their model references."""
    gc.collect()
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_available():
        torch.cuda.synchronize()
        torch.cuda.empty_cache()
        torch.cuda.ipc_collect()


def peak_vram_gb() -> float | None:
    torch = sys.modules.get("torch")
    if torch is None or not torch.cuda.is_available():
        return None
    return torch.cuda.max_memory_allocated() / 1024**3


@contextmanager
def gpu_lock(path: Path = ROOT / "data" / "gpu.lock"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"Waiting for GPU lock: {path}", flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def stage_main_guard(min_gb: float):
    with gpu_lock():
        assert_free_vram(min_gb)
        yield
