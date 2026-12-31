"""Local dialogue TTS backends and line-level output helpers."""

from __future__ import annotations

import gc
from abc import ABC, abstractmethod
from pathlib import Path

import numpy as np
import soundfile as sf
import torch


class TTSEngine(ABC):
    name: str

    @abstractmethod
    def synthesize(
        self,
        text: str,
        voice_id_or_ref_wav: str,
        output_path: Path,
    ) -> float:
        """Write one WAV and return its exact duration in seconds."""

    def close(self) -> None:
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


class KokoroTTS(TTSEngine):
    name = "kokoro"

    def __init__(
        self,
        language: str = "en",
        sample_rate: int = 24000,
        speech_speed: float = 1.0,
    ) -> None:
        from kokoro import KPipeline

        language_code = "a" if language.startswith("en") else "h"
        self.pipeline = KPipeline(lang_code=language_code)
        self.sample_rate = sample_rate
        self.speech_speed = speech_speed

    def synthesize(
        self,
        text: str,
        voice_id_or_ref_wav: str,
        output_path: Path,
    ) -> float:
        audio_parts = []
        for generated in self.pipeline(
            text,
            voice=voice_id_or_ref_wav,
            speed=self.speech_speed,
            split_pattern=r"\n+",
        ):
            audio_parts.append(np.asarray(generated.audio, dtype=np.float32))
        if not audio_parts:
            raise RuntimeError("Kokoro returned no audio")
        samples = np.concatenate(audio_parts)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(output_path, samples, self.sample_rate, subtype="PCM_16")
        return float(len(samples) / self.sample_rate)

    def close(self) -> None:
        del self.pipeline
        super().close()


class Qwen3TTS(TTSEngine):
    name = "qwen3_tts"

    def __init__(
        self,
        model_name: str = "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
        sample_rate: int = 24000,
    ) -> None:
        try:
            from qwen_tts import Qwen3TTSModel
        except ImportError as exc:
            raise RuntimeError(
                "qwen-tts is required for cloned voices; install the optional dependency"
            ) from exc
        self.model = Qwen3TTSModel.from_pretrained(
            model_name,
            device_map="cuda" if torch.cuda.is_available() else "cpu",
            torch_dtype=torch.bfloat16 if torch.cuda.is_available() else torch.float32,
        )
        self.sample_rate = sample_rate

    def synthesize(
        self,
        text: str,
        voice_id_or_ref_wav: str,
        output_path: Path,
    ) -> float:
        reference = Path(voice_id_or_ref_wav)
        if not reference.is_file():
            raise FileNotFoundError(f"Qwen3 voice reference WAV is missing: {reference}")
        wavs, rate = self.model.generate_voice_clone(
            text=text,
            reference_audio=str(reference),
        )
        samples = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
        self.sample_rate = int(rate)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(output_path, samples, self.sample_rate, subtype="PCM_16")
        return float(len(samples) / self.sample_rate)

    def close(self) -> None:
        del self.model
        super().close()
