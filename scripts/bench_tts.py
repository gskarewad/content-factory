#!/usr/bin/env python3
"""Generate comparable voice samples for human review."""

import argparse
import time
from pathlib import Path

from common import load_settings
from generate_tts_offline import _write_wav
from gpu import peak_vram_gb, stage_main_guard
from local_tts import make_engine
from offline_config import load_offline


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = (
    "नमस्कार, ही एका छोट्या गावाची गोष्ट आहे.",
    "एके दिवशी तिला अचानक एक जुनी पेटी सापडली.",
    "बारा वर्षांनंतर सगळे पुन्हा त्या घरात जमले.",
    "रात्री वारा वाहत होता आणि दार हळूहळू उघडले.",
    "तिने फोन उचलला आणि आपल्या मित्राला मेसेज पाठवला.",
    "त्याने म्हटले, आपण आता काय करायचे?",
    "डोंगराच्या पलीकडे एक सुंदर नदी वाहत होती.",
    "हे रहस्य कुणालाच माहीत नव्हते.",
    "तिच्या चेहऱ्यावर हसू उमटले, पण डोळ्यांत पाणी होते.",
    "शेवटी सगळ्यांना घरी जाण्याचा मार्ग सापडला.",
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=["indic_parler", "indicf5", "fake"], default="indic_parler")
    parser.add_argument("--model")
    parser.add_argument("--revision")
    parser.add_argument("--reference-audio")
    parser.add_argument("--reference-text")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    cfg = load_offline(load_settings())
    cfg["tts"]["engine"] = args.engine
    for argument, key in ((args.model, "model"), (args.revision, "revision"),
                          (args.reference_audio, "reference_audio"), (args.reference_text, "reference_text")):
        if argument is not None:
            cfg["tts"][key] = argument
    if args.engine == "indicf5" and not all((args.model, args.revision, args.reference_audio, args.reference_text)):
        parser.error("IndicF5 requires --model, --revision, --reference-audio and --reference-text")
    print(f"Engine: {args.engine}; samples per voice: {len(SAMPLES)}")
    if args.dry_run:
        return
    if args.engine == "fake":
        from contextlib import nullcontext
        guard = nullcontext()
    else:
        guard = stage_main_guard(cfg["gpu"]["min_free_vram_gb"])
    with guard:
        engine = make_engine(cfg["tts"])
        try:
            speakers = ({"reference": "reference"} if args.engine == "indicf5" else cfg["tts"]["speakers"])
            for gender, speaker in speakers.items():
                folder = ROOT / "output" / "tts-test" / f"{args.engine}-{gender}"
                folder.mkdir(parents=True, exist_ok=True)
                started = time.monotonic()
                audio_seconds = 0.0
                for index, text in enumerate(SAMPLES, 1):
                    audio = engine.synthesize(text, voice=speaker, seed=cfg["tts"]["seed"] + index)
                    _write_wav(folder / f"sample-{index:02d}.wav", audio, engine.sample_rate)
                    duration = len(audio) / engine.sample_rate
                    if duration <= 0:
                        raise RuntimeError(f"Empty audio from {args.engine} for sample {index}")
                    audio_seconds += duration
                    print(f"{gender} {index:02}: {duration:.2f}s, {len(text) / duration:.1f} chars/sec")
                elapsed = time.monotonic() - started
                peak = peak_vram_gb()
                print(f"{gender}: {elapsed / audio_seconds:.2f}x real time; "
                      f"peak VRAM: {f'{peak:.2f} GiB' if peak is not None else 'unavailable'}")
        finally:
            engine.close()


if __name__ == "__main__":
    main()
