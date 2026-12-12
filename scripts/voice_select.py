"""Estimate source pitch for selecting a configurable narration voice."""

import subprocess
from pathlib import Path

from common import resolve_binary


ROOT = Path(__file__).resolve().parents[1]


def estimate_median_f0(path: Path) -> float | None:
    import numpy as np

    sample_rate = 16000
    result = subprocess.run(
        [str(resolve_binary("ffmpeg", ROOT)), "-v", "error", "-t", "60", "-i", str(path),
         "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"],
        capture_output=True, check=True,
    )
    samples = np.frombuffer(result.stdout, dtype="<f4")
    frame_size = 640
    estimates = []
    for offset in range(0, len(samples) - frame_size + 1, frame_size // 2):
        frame = samples[offset:offset + frame_size].astype(np.float64)
        frame -= frame.mean()
        if np.sqrt(np.mean(frame * frame)) < 0.01:
            continue
        correlation = np.correlate(frame, frame, mode="full")[frame_size - 1:]
        first, last = sample_rate // 350, sample_rate // 60
        # Normalize by overlapping energy to reduce preference for shorter lags.
        lags = np.arange(first, min(last, frame_size - 1) + 1)
        left_energy = np.cumsum(frame * frame)
        energy_a = left_energy[frame_size - lags - 1]
        energy_b = left_energy[-1] - left_energy[lags - 1]
        denominator = np.sqrt(energy_a * energy_b)
        scores = correlation[lags] / np.maximum(denominator, 1e-12)
        peaks = np.flatnonzero((scores[1:-1] >= scores[:-2]) & (scores[1:-1] >= scores[2:])) + 1
        eligible = peaks[scores[peaks] >= 0.98 * scores.max()]
        best = int(eligible[0]) if eligible.size else int(np.argmax(scores))
        if scores[best] >= 0.7:
            estimates.append(sample_rate / int(lags[best]))
    return float(np.median(estimates)) if estimates else None


def pick_gender(f0: float | None, threshold: float = 165.0) -> str:
    if f0 is None:
        return "unknown"
    if not 60 <= f0 <= 350:
        raise ValueError("Median pitch must be in the range 60–350 Hz")
    return "male" if f0 < threshold else "female"
