import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
import wave
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv
from google import genai

from common import resolve_binary, resolve_model_settings
from narration import CHUNK_LIMIT, PLAN_VERSION, STYLES, delivery_plan, detect_narrator_voice, file_hash, split_chunks


ROOT = Path(__file__).resolve().parent.parent
DAILY_LIMIT = 10


class DailyLimitReached(Exception):
    pass


def retry_unavailable(operation, label, can_retry=None):
    delays = (10, 20, 40)
    for attempt in range(len(delays) + 1):
        try:
            return operation()
        except genai.errors.ServerError as exc:
            if exc.code != 503 or attempt == len(delays):
                raise
            if can_retry is not None and not can_retry():
                raise DailyLimitReached() from exc
            delay = delays[attempt]
            print(f"{label} unavailable (503); retrying in {delay}s.", flush=True)
            time.sleep(delay)


def save_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def audio_from_response(response):
    if response.status != "completed":
        raise RuntimeError(f"TTS interaction did not complete: {response.status}")
    for step in (response.steps or []):
        if step.type == "model_output" and step.error:
            raise RuntimeError(f"TTS model output failed: {step.error}")
    blocks = [
        item for step in (response.steps or [])
        if step.type == "model_output"
        for item in (step.content or [])
        if item.type == "audio"
    ]
    if not blocks and response.output_audio:
        blocks = [response.output_audio]
    if not blocks:
        raise RuntimeError("No audio returned by Gemini")

    frames = []
    params = None
    for block in blocks:
        if not block.data:
            raise RuntimeError("Gemini returned an empty audio block")
        with wave.open(io.BytesIO(base64.b64decode(block.data, validate=True)), "rb") as audio:
            block_params = (audio.getnchannels(), audio.getsampwidth(), audio.getframerate())
            if params is not None and block_params != params:
                raise RuntimeError("Gemini returned incompatible audio blocks")
            params = block_params
            frames.append(audio.readframes(audio.getnframes()))
    if not any(frames):
        raise RuntimeError("Gemini returned empty audio")
    result = io.BytesIO()
    with wave.open(result, "wb") as audio:
        audio.setnchannels(params[0])
        audio.setsampwidth(params[1])
        audio.setframerate(params[2])
        audio.writeframes(b"".join(frames))
    return result.getvalue()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("script", help="Marathi narration text file")
    parser.add_argument("--model", choices=["premium", "lite"], default="premium")
    parser.add_argument("--video-id", required=True, help="YouTube video ID")
    parser.add_argument("--source-audio", help="Original audio for narrator voice selection")
    parser.add_argument("--output-dir", help="Directory for generated audio and progress")
    parser.add_argument("--voice", help="Override automatic narrator voice selection")
    parser.add_argument("--speed", type=float, help="Override output.speech_speed from config/settings.json")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    settings = resolve_model_settings(json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8")))
    models = settings["models"]
    model = models["tts"] if args.model == "premium" else models["tts_lite"]
    analysis_model = models["refinement"]
    tts_settings = settings.get("tts", {})
    voices = {
        "feminine": tts_settings.get("feminine_voice", "Kore"),
        "masculine": tts_settings.get("masculine_voice", "Charon"),
    }
    override = args.voice or tts_settings.get("voice_override")
    source = Path(args.script).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Script not found: {source}")
    source_audio = Path(args.source_audio).expanduser().resolve() if args.source_audio else None
    if source_audio and not source_audio.is_file():
        raise FileNotFoundError(f"Original audio not found: {source_audio}")
    chunks = split_chunks(source.read_text(encoding="utf-8"))
    if not chunks:
        raise ValueError("Narration script is empty")
    speech_speed = float(args.speed if args.speed is not None else settings.get("output", {}).get("speech_speed", 1.0))
    if not 0.5 <= speech_speed <= 2.0:
        raise ValueError("output.speech_speed must be between 0.5 and 2.0")

    audio_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else ROOT / "data/audio" / args.video_id
    chunks_dir = audio_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    progress_file = audio_dir / "tts-progress.json"
    usage_file = ROOT / "data/tts-usage.json"
    signature = {
        "source_hash": file_hash(source),
        "source_audio_hash": file_hash(source_audio) if source_audio and not override else None,
        "model": model,
        "analysis_model": analysis_model,
        "voice_override": override,
        "voices": voices,
        "plan_version": PLAN_VERSION,
        "chunk_limit": CHUNK_LIMIT,
        "styles": STYLES,
    }
    progress = json.loads(progress_file.read_text(encoding="utf-8")) if progress_file.exists() else None
    if progress is not None and progress.get("signature") != signature:
        raise RuntimeError(
            "Existing TTS progress does not match this script, audio, model, voice or delivery plan. "
            "Use a separate video ID/output folder to preserve the existing run."
        )
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options={"api_version": "v1beta"})
    ffmpeg = resolve_binary("ffmpeg", ROOT)
    if progress is None:
        if override:
            presentation, voice = "override", override
        elif source_audio:
            presentation, voice = retry_unavailable(
                lambda: detect_narrator_voice(
                    client, analysis_model, source_audio, ffmpeg,
                    resolve_binary("ffprobe", ROOT), voices,
                ),
                "Voice analysis model",
            )
            if presentation == "unknown":
                print(f"Warning: narrator voice was uncertain; using default {voice}.", flush=True)
        else:
            presentation, voice = "unknown", voices["feminine"]
            print(f"Warning: original audio not provided; using default {voice}.", flush=True)
        progress = {"signature": signature, "presentation": presentation, "voice": voice, "chunks": {}}
        save_json(progress_file, progress)
    voice = progress["voice"]

    usage = json.loads(usage_file.read_text(encoding="utf-8")) if usage_file.exists() else {}
    today = date.today().isoformat()
    usage.setdefault(today, {})
    used = usage[today].get(model, 0)
    print(f"Story: {args.video_id}\nModel: {model}\nVoice: {voice} ({progress['presentation']})")
    print(f"Chunks: {len(chunks)}\nToday's usage: {used}/{DAILY_LIMIT}")

    def request_audio(content):
        nonlocal used
        used += 1
        usage[today][model] = used
        usage_file.parent.mkdir(parents=True, exist_ok=True)
        save_json(usage_file, usage)
        return client.interactions.create(
            model=model, input=[{"type": "user_input", "content": content}],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": voice}]},
        )

    for index, chunk in enumerate(chunks, 1):
        key = str(index)
        output = chunks_dir / f"chunk-{index:03d}.wav"
        entry = progress["chunks"].setdefault(key, {})
        if entry.get("status") == "completed" and output.is_file():
            print(f"[{index}/{len(chunks)}] Already completed; skipping.")
            continue
        if used >= DAILY_LIMIT:
            print("Daily model request limit reached. Run again tomorrow.")
            break
        if "passages" not in entry:
            entry["passages"] = retry_unavailable(
                lambda: delivery_plan(client, analysis_model, chunk), "Delivery planning model"
            )
            save_json(progress_file, progress)
        passages = entry["passages"]
        if "".join(p["text"] for p in passages) != chunk or any(p["style"] not in STYLES for p in passages):
            raise RuntimeError(f"Saved delivery plan for chunk {index} is invalid")
        content = [
            {"type": "text", "text": p["text"], "annotations": [
                {"type": "speech_metadata", "style": STYLES[p["style"]]}
            ]}
            for p in passages
        ]
        print(f"[{index}/{len(chunks)}] Generating ({len(chunk)} characters, {len(passages)} passages)...")
        try:
            response = retry_unavailable(
                lambda: request_audio(content), "TTS model", can_retry=lambda: used < DAILY_LIMIT
            )
            audio_bytes = audio_from_response(response)
            temporary = output.with_suffix(".tmp.wav")
            temporary.write_bytes(audio_bytes)
            temporary.replace(output)
            entry.update(status="completed", file=str(output), completed_at=datetime.now().isoformat())
            progress["updated_at"] = datetime.now().isoformat()
            save_json(progress_file, progress)
            print(f"Saved: {output}")
        except DailyLimitReached:
            entry.update(status="pending_quota", attempted_at=datetime.now().isoformat())
            save_json(progress_file, progress)
            print("Daily model request limit reached after a 503. Run again tomorrow.", flush=True)
            break
        except Exception as exc:
            entry.update(status="failed", error=str(exc), attempted_at=datetime.now().isoformat())
            save_json(progress_file, progress)
            raise

    completed = sum(
        1 for i in range(1, len(chunks) + 1)
        if progress["chunks"].get(str(i), {}).get("status") == "completed"
        and (chunks_dir / f"chunk-{i:03d}.wav").is_file()
    )
    print(f"Completed chunks: {completed}/{len(chunks)}\nProgress: {progress_file}\nUsage ledger: {usage_file}")
    if completed != len(chunks):
        print("Final narration not created: some TTS chunks are still incomplete.")
        return
    final_audio = audio_dir / "marathi-kore-full.wav"
    raw_audio = audio_dir / "marathi-kore-full-raw.wav"
    concat_list = audio_dir / "tts-concat.txt"
    entries = [f"file '{(chunks_dir / f'chunk-{i:03d}.wav').resolve()}'" for i in range(1, len(chunks) + 1)]
    concat_list.write_text("\n".join(entries) + "\n", encoding="utf-8")
    subprocess.run(
        [str(ffmpeg), "-hide_banner", "-y", "-f", "concat", "-safe", "0",
         "-i", str(concat_list), "-c", "copy", str(raw_audio)],
        check=True,
    )
    concat_list.unlink(missing_ok=True)
    tmp_final_audio = final_audio.with_suffix(".tmp.wav")
    subprocess.run(
        [str(ffmpeg), "-hide_banner", "-y", "-i", str(raw_audio),
         "-af", f"atempo={speech_speed}", "-c:a", "pcm_s16le", str(tmp_final_audio)],
        check=True,
    )
    tmp_final_audio.replace(final_audio)
    print(f"Original narration: {raw_audio}\nFinal narration ({speech_speed}x): {final_audio}")


if __name__ == "__main__":
    main()
