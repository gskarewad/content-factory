import argparse
import base64
import json
import os
import re
import sys
import subprocess
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv
from google import genai

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from common import resolve_binary

ROOT = SCRIPTS_DIR.parent
load_dotenv(ROOT / ".env")

SETTINGS = json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8"))
MODELS = SETTINGS["models"]

parser = argparse.ArgumentParser()
parser.add_argument("script", help="Approved Marathi text file")
parser.add_argument("--model", choices=["premium", "lite"], default="premium")
parser.add_argument("--video-id", required=True, help="YouTube video ID")
parser.add_argument("--speed", type=float, help="Override output.speech_speed from config/settings.json")
args = parser.parse_args()

MODEL = MODELS["tts"] if args.model == "premium" else MODELS["tts_lite"]
VOICE = "Kore"
DAILY_LIMIT = 10
CHUNK_LIMIT = 7000

source = Path(args.script).expanduser().resolve()
if not source.is_file():
    sys.exit(f"Script not found: {source}")

video_id = args.video_id
audio_dir = ROOT / "data/audio" / video_id
chunks_dir = audio_dir / "chunks"
chunks_dir.mkdir(parents=True, exist_ok=True)

progress_file = audio_dir / "tts-progress.json"
usage_file = ROOT / "data/tts-usage.json"

paragraphs = [
    p.strip() for p in source.read_text(encoding="utf-8").split("\n\n")
    if p.strip()
]

chunks = []
current = ""

for paragraph in paragraphs:
    candidate = f"{current}\n\n{paragraph}" if current else paragraph

    if len(candidate) <= CHUNK_LIMIT:
        current = candidate
    else:
        if current:
            chunks.append(current)
        current = paragraph

        while len(current) > CHUNK_LIMIT:
            split_at = current.rfind("।", 0, CHUNK_LIMIT)
            if split_at < CHUNK_LIMIT // 2:
                split_at = current.rfind(" ", 0, CHUNK_LIMIT)
            if split_at < 1:
                split_at = CHUNK_LIMIT
            chunks.append(current[:split_at].strip())
            current = current[split_at:].strip()

if current:
    chunks.append(current)

progress = json.loads(progress_file.read_text()) if progress_file.exists() else {}
progress.setdefault("source", str(source))
progress.setdefault("model", MODEL)
progress.setdefault("voice", VOICE)
progress.setdefault("chunks", {})

if progress["model"] != MODEL or progress["voice"] != VOICE:
    sys.exit("Model or voice differs from existing progress. Use a separate output folder.")

usage = json.loads(usage_file.read_text()) if usage_file.exists() else {}
today = date.today().isoformat()
usage.setdefault(today, {})
used = usage[today].get(MODEL, 0)

print(f"Story: {video_id}")
print(f"Model: {MODEL}")
print(f"Voice: {VOICE}")
print(f"Chunks: {len(chunks)}")
print(f"Today's usage: {used}/{DAILY_LIMIT}")

client = genai.Client(
    api_key=os.environ["GEMINI_API_KEY"],
    http_options={"api_version": "v1beta"}
)

for index, chunk in enumerate(chunks, 1):
    key = str(index)
    output = chunks_dir / f"chunk-{index:03d}.wav"

    if progress["chunks"].get(key, {}).get("status") == "completed" and output.is_file():
        print(f"[{index}/{len(chunks)}] Already completed; skipping.")
        continue

    if used >= DAILY_LIMIT:
        print("Daily model request limit reached. Run again tomorrow.")
        break

    print(f"[{index}/{len(chunks)}] Generating ({len(chunk)} characters)...")

    # Count before sending: a failed request may still consume quota.
    used += 1
    usage[today][MODEL] = used
    usage_file.parent.mkdir(parents=True, exist_ok=True)
    usage_file.write_text(json.dumps(usage, indent=2))

    try:
        response = client.interactions.create(
            model=MODEL,
            input=[{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": chunk,
                    "annotations": [{
                        "type": "speech_metadata",
                        "style": "Natural Marathi storytelling, warm expressive female narrator, clear pronunciation, moderate pace, emotionally engaging."
                    }]
                }]
            }],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": VOICE}]}
        )

        if not response.output_audio or not response.output_audio.data:
            raise RuntimeError("No audio returned by Gemini")

        audio_bytes = base64.b64decode(response.output_audio.data)
        output.write_bytes(audio_bytes)

        progress["chunks"][key] = {
            "status": "completed",
            "file": str(output),
            "characters": len(chunk),
            "model": MODEL,
            "voice": VOICE,
            "completed_at": datetime.now().isoformat()
        }
        progress["total_chunks"] = len(chunks)
        progress["updated_at"] = datetime.now().isoformat()
        progress_file.write_text(json.dumps(progress, indent=2))

        print(f"Saved: {output}")

    except Exception as exc:
        progress["chunks"][key] = {
            "status": "failed",
            "error": str(exc),
            "model": MODEL,
            "attempted_at": datetime.now().isoformat()
        }
        progress_file.write_text(json.dumps(progress, indent=2))
        print(f"Request failed: {exc}")
        print("Stopped without retrying. Check the error before continuing.")
        sys.exit(1)

completed = sum(
    1 for i in range(1, len(chunks) + 1)
    if progress["chunks"].get(str(i), {}).get("status") == "completed"
)

print(f"Completed chunks: {completed}/{len(chunks)}")
print(f"Progress: {progress_file}")
print(f"Usage ledger: {usage_file}")

if completed == len(chunks):
    final_audio = audio_dir / "marathi-kore-full.wav"
    raw_audio = audio_dir / "marathi-kore-full-raw.wav"
    concat_list = audio_dir / "tts-concat.txt"

    entries = [
        f"file '{(chunks_dir / f'chunk-{i:03d}.wav').resolve()}'"
        for i in range(1, len(chunks) + 1)
    ]
    concat_list.write_text("\n".join(entries) + "\n")

    ffmpeg = resolve_binary("ffmpeg", ROOT)
    subprocess.run([
        str(ffmpeg), "-hide_banner", "-y",
        "-f", "concat", "-safe", "0",
        "-i", str(concat_list),
        "-c", "copy", str(raw_audio)
    ], check=True)

    concat_list.unlink(missing_ok=True)

    speech_speed = float(args.speed if args.speed is not None else SETTINGS.get("output", {}).get("speech_speed", 1.0))
    if not 0.5 <= speech_speed <= 2.0:
        raise ValueError("output.speech_speed must be between 0.5 and 2.0")

    tmp_final_audio = final_audio.with_suffix(".tmp.wav")
    subprocess.run([
        str(ffmpeg), "-hide_banner", "-y",
        "-i", str(raw_audio),
        "-af", f"atempo={speech_speed}",
        "-c:a", "pcm_s16le", str(tmp_final_audio)
    ], check=True)
    tmp_final_audio.replace(final_audio)

    print(f"Original narration: {raw_audio}")
    print(f"Final narration ({speech_speed}x): {final_audio}")
else:
    print("Final narration not created: some TTS chunks are still incomplete.")
