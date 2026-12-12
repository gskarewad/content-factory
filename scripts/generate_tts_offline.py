#!/usr/bin/env python3
"""Generate resumable, timestamped Marathi narration locally."""

import argparse
import json
import re
import subprocess
import wave
from pathlib import Path

from common import load_settings, resolve_binary
from gpu import stage_main_guard
from local_tts import make_engine
from offline_config import load_offline, stage_signature, work_id
from story_bible import save_json
from tts_normalize import NORMALIZER_VERSION, normalize
from voice_select import estimate_median_f0, pick_gender


ROOT = Path(__file__).resolve().parents[1]


def split_utterances(text, limit):
    if limit < 1:
        raise ValueError("Utterance limit must be positive")
    utterances = []
    paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", text) if paragraph.strip()]
    for paragraph_index, paragraph in enumerate(paragraphs):
        sentences = re.split(r"(?<=[।.!?])\s+", " ".join(paragraph.split()))
        for sentence in sentences:
            while len(sentence) > limit:
                cut = max(sentence.rfind(" ", 0, limit + 1), sentence.rfind(",", 0, limit + 1) + 1)
                if cut < 1:
                    cut = limit
                chunk, sentence = sentence[:cut].strip(), sentence[cut:].strip()
                if chunk:
                    utterances.append({"paragraph": paragraph_index, "text": normalize(chunk)})
            if sentence:
                utterances.append({"paragraph": paragraph_index, "text": normalize(sentence)})
    utterances = [item for item in utterances if item["text"]]
    if not utterances:
        raise ValueError("Narration contains no text after normalization")
    return utterances


def _write_wav(path, samples, rate):
    import numpy as np

    encoded = np.clip(np.asarray(samples) * 32767, -32768, 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(encoded)


def _clean_audio(audio, rate, target_db):
    import numpy as np

    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    if not len(samples) or not np.isfinite(samples).all():
        raise ValueError("Model produced empty or non-finite audio")
    audible = np.flatnonzero(np.abs(samples) >= 10 ** (-45 / 20))
    if not len(audible):
        raise ValueError("Model produced silence")
    keep = round(rate * 0.08)
    samples = samples[max(0, int(audible[0]) - keep):min(len(samples), int(audible[-1]) + keep + 1)]
    rms = float(np.sqrt(np.mean(samples * samples)))
    gain = 10 ** (target_db / 20) / rms
    peak = float(np.max(np.abs(samples)))
    gain = min(gain, 10 ** (-1 / 20) / peak)
    return samples * gain


def _speed_wav(raw, output, speed, rate):
    temporary = output.with_suffix(".tmp.wav")
    ffmpeg = resolve_binary("ffmpeg", ROOT)
    subprocess.run(
        [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(raw),
         "-af", f"atempo={speed}", "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", str(temporary)],
        check=True,
    )
    temporary.replace(output)


def generate_narration(source, video_id, output_dir, cfg, speed, voice, engine, source_audio=None,
                       limit_seconds=None):
    utterances = split_utterances(source.read_text(encoding="utf-8"), cfg["max_chars_per_utterance"])
    inputs = [source] + ([source_audio] if source_audio else [])
    signature = stage_signature("offline_tts", cfg, inputs, {
        "normalizer_version": NORMALIZER_VERSION, "speed": speed, "voice": voice,
        "sample_rate": engine.sample_rate, "limit_seconds": limit_seconds,
    })
    output_dir.mkdir(parents=True, exist_ok=True)
    chunk_dir = output_dir / "utt"
    chunk_dir.mkdir(exist_ok=True)
    progress_path = output_dir / "tts-progress.json"
    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if progress["signature"] != signature:
            raise RuntimeError("TTS progress does not match the script, voice, speed or model settings")
    else:
        progress = {"signature": signature, "chunks": {}}
        save_json(progress_path, progress)
    rate = engine.sample_rate
    elapsed = 0.0
    selected = []
    for index, item in enumerate(utterances):
        path = chunk_dir / f"utt-{index + 1:05d}.wav"
        entry = progress["chunks"].get(str(index))
        if entry and entry["status"] == "completed" and path.is_file() and path.stat().st_size:
            with wave.open(str(path), "rb") as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, rate):
                    raise ValueError(f"Existing utterance has incompatible WAV format: {path}")
                duration = wav.getnframes() / rate
        else:
            for attempt in range(cfg["max_retries"] + 1):
                try:
                    samples = _clean_audio(
                        engine.synthesize(item["text"], voice=voice, seed=cfg["seed"] + index + attempt),
                        rate, cfg["target_rms_dbfs"],
                    )
                except ValueError as error:
                    print(f"Utterance {index + 1}: {error}; retry {attempt + 1}", flush=True)
                    continue
                cps = len(item["text"]) / (len(samples) / rate)
                if cfg["qa"]["min_cps"] <= cps <= cfg["qa"]["max_cps"]:
                    break
                print(f"Utterance {index + 1}: {cps:.1f} chars/sec outside QA range; retry {attempt + 1}", flush=True)
            else:
                raise RuntimeError(f"Utterance {index + 1} failed duration QA after {cfg['max_retries'] + 1} attempts")
            raw = chunk_dir / f"utt-{index + 1:05d}.raw.wav"
            _write_wav(raw, samples, rate)
            try:
                _speed_wav(raw, path, speed, rate)
            finally:
                raw.unlink(missing_ok=True)
            with wave.open(str(path), "rb") as wav:
                duration = wav.getnframes() / rate
            progress["chunks"][str(index)] = {"status": "completed", "file": str(path), "duration": duration}
            save_json(progress_path, progress)
        selected.append((item, path))
        elapsed += duration
        if limit_seconds is not None and elapsed >= limit_seconds:
            break
    final = output_dir / "marathi-full.wav"
    temporary = output_dir / "marathi-full.tmp.wav"
    timeline_items = []
    position = 0
    with wave.open(str(temporary), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for index, (item, path) in enumerate(selected):
            with wave.open(str(path), "rb") as chunk:
                frames = chunk.getnframes()
                out.writeframesraw(chunk.readframes(frames))
            timeline_items.append({"index": index, **item, "start": position / rate,
                                   "end": (position + frames) / rate})
            position += frames
            if index + 1 < len(selected):
                pause = cfg["paragraph_pause_ms"] if item["paragraph"] != selected[index + 1][0]["paragraph"] \
                    else cfg["sentence_pause_ms"]
                silence = round(rate * pause / 1000)
                out.writeframesraw(b"\0\0" * silence)
                position += silence
    temporary.replace(final)
    save_json(output_dir / "timeline.json", {
        "version": 1, "sample_rate": rate, "speech_speed": speed, "total_samples": position,
        "total_seconds": position / rate, "engine": engine.name, "voice": voice,
        "utterances": timeline_items,
    })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("script", type=Path)
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--source-audio", type=Path)
    parser.add_argument("--engine", choices=["indic_parler", "indicf5", "fake"])
    parser.add_argument("--voice")
    parser.add_argument("--speed", type=float)
    parser.add_argument("--limit-seconds", type=float)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if not args.video_id.endswith("-offline") or work_id(args.video_id[:-8]) != args.video_id:
        parser.error("--video-id must be a valid <video-id>-offline identifier")
    if args.limit_seconds is not None and (args.limit_seconds <= 0 or args.output_dir is None):
        parser.error("--limit-seconds requires a positive value and a separate --output-dir")
    settings = load_settings()
    offline = load_offline(settings)
    cfg = offline["tts"]
    if args.engine:
        cfg["engine"] = args.engine
    speed = args.speed if args.speed is not None else cfg["speech_speed"]
    if speed is None:
        speed = settings.get("output", {}).get("speech_speed", 1.0)
    if not 0.5 <= speed <= 2:
        parser.error("--speed must be between 0.5 and 2.0")
    gender = cfg["gender"]
    if not args.voice and gender == "auto":
        gender = pick_gender(estimate_median_f0(args.source_audio)) if args.source_audio else "unknown"
        if gender == "unknown":
            print("Warning: could not estimate voice pitch; using configured female speaker.", flush=True)
            gender = "female"
        else:
            print(f"Voice selected from estimated source pitch: {gender}; override with --voice if needed.", flush=True)
    voice = args.voice or cfg["speakers"][gender]
    out = args.output_dir or ROOT / "data" / "audio" / args.video_id
    with stage_main_guard(offline["gpu"]["min_free_vram_gb"]):
        engine = make_engine(cfg)
        try:
            generate_narration(args.script, args.video_id, out, cfg, speed, voice, engine,
                               args.source_audio, args.limit_seconds)
        finally:
            engine.close()


if __name__ == "__main__":
    main()
