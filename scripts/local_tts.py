"""Local speech synthesis engines, loaded only when selected."""

from pathlib import Path

from gpu import release


ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "models" / "tts"


class IndicParlerEngine:
    name = "indic_parler"

    def __init__(self, cfg):
        import torch
        from parler_tts import ParlerTTSForConditionalGeneration
        from transformers import AutoTokenizer

        if not torch.cuda.is_available():
            raise RuntimeError("Indic Parler-TTS requires an available CUDA GPU")
        self.torch = torch
        self.description = cfg["description"]
        options = {"cache_dir": str(MODEL_DIR), "local_files_only": True}
        if cfg.get("revision"):
            options["revision"] = cfg["revision"]
        self.model = ParlerTTSForConditionalGeneration.from_pretrained(
            cfg["model"], torch_dtype=getattr(torch, cfg["dtype"]), **options
        ).to("cuda")
        self.tokenizer = AutoTokenizer.from_pretrained(cfg["model"], **options)
        # The description encoder is a separate model repository.
        self.description_tokenizer = AutoTokenizer.from_pretrained(
            self.model.config.text_encoder._name_or_path,
            cache_dir=str(MODEL_DIR), local_files_only=True,
        )
        self.sample_rate = self.model.config.sampling_rate

    def synthesize(self, text, *, voice, seed):
        torch = self.torch
        torch.manual_seed(seed)
        description = self.description_tokenizer(
            f"{voice}'s voice. {self.description}", return_tensors="pt"
        ).to("cuda")
        prompt = self.tokenizer(text, return_tensors="pt").to("cuda")
        with torch.inference_mode():
            audio = self.model.generate(
                input_ids=description.input_ids, attention_mask=description.attention_mask,
                prompt_input_ids=prompt.input_ids, prompt_attention_mask=prompt.attention_mask,
            )
        return audio.cpu().numpy().squeeze()

    def close(self):
        del self.model
        del self.tokenizer
        del self.description_tokenizer
        release()


class IndicF5Engine:
    name = "indicf5"

    def __init__(self, cfg):
        import torch
        from transformers import AutoModel

        if not cfg.get("revision"):
            raise ValueError("IndicF5 remote code requires a pinned offline.tts.revision")
        if not cfg.get("reference_audio") or not cfg.get("reference_text"):
            raise ValueError("IndicF5 requires reference_audio and reference_text")
        if not Path(cfg["reference_audio"]).is_file():
            raise FileNotFoundError(f"Reference audio not found: {cfg['reference_audio']}")
        if not torch.cuda.is_available():
            raise RuntimeError("IndicF5 requires an available CUDA GPU")
        self.torch = torch
        self.reference_audio = cfg["reference_audio"]
        self.reference_text = cfg["reference_text"]
        self.model = AutoModel.from_pretrained(
            cfg["model"], revision=cfg["revision"], trust_remote_code=True,
            cache_dir=str(MODEL_DIR), local_files_only=True,
        ).to("cuda")
        self.sample_rate = 24000

    def synthesize(self, text, *, voice, seed):
        import numpy as np
        self.torch.manual_seed(seed)
        audio = np.asarray(self.model(text, ref_audio_path=self.reference_audio, ref_text=self.reference_text))
        if audio.dtype == np.int16:
            return audio.astype("float32") / 32768.0
        return audio.astype("float32")

    def close(self):
        del self.model
        release()


class FakeEngine:
    name = "fake"

    def __init__(self, cfg):
        self.sample_rate = cfg["sample_rate"]

    def synthesize(self, text, *, voice, seed):
        import numpy as np
        frames = max(1, round(len(text) / 12 * self.sample_rate))
        return (0.1 * np.sin(2 * np.pi * 220 * np.arange(frames) / self.sample_rate)).astype("float32")

    def close(self):
        pass


def make_engine(cfg):
    engines = {"indic_parler": IndicParlerEngine, "indicf5": IndicF5Engine, "fake": FakeEngine}
    try:
        engine = engines[cfg["engine"]]
    except KeyError as error:
        raise ValueError(f"Unsupported local TTS engine: {cfg['engine']}") from error
    return engine(cfg)
