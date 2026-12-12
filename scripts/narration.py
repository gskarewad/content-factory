"""Planning helpers for expressive narration."""

import hashlib
import io
import json
import re
import subprocess
import wave
from pathlib import Path

from google.genai import types


CHUNK_LIMIT = 7000
PASSAGE_LIMIT = 600
PLAN_VERSION = 1
STYLES = {
    "conversational": "warm, conversational",
    "suspenseful": "quiet, suspenseful",
    "energetic": "energetic, urgent",
    "emotional": "soft, reflective",
    "revelatory": "measured, surprised",
}


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def split_chunks(text):
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks = []
    current = ""
    for paragraph in paragraphs:
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= CHUNK_LIMIT:
            current = candidate
            continue
        if current:
            chunks.append(current)
        current = paragraph
        while len(current) > CHUNK_LIMIT:
            split_at = current.rfind("।", 0, CHUNK_LIMIT)
            if split_at >= CHUNK_LIMIT // 2:
                split_at += 1
            else:
                split_at = current.rfind(" ", 0, CHUNK_LIMIT)
            if split_at < 1:
                split_at = CHUNK_LIMIT
            chunks.append(current[:split_at].strip())
            current = current[split_at:].strip()
    if current:
        chunks.append(current)
    return chunks


def split_passages(chunk):
    sentences = re.split(r"(?<=[।.!?])(?=\s|$)", chunk)
    passages = []
    current = ""
    for sentence in sentences:
        if current and len(current) + len(sentence) > PASSAGE_LIMIT:
            passages.append(current)
            current = ""
        current += sentence
    if current:
        passages.append(current)
    return passages


def delivery_plan(client, model, chunk):
    passages = split_passages(chunk)
    prompt = (
        "Choose a restrained narration style for each numbered passage, using "
        "the surrounding story as context. Do not rewrite or omit text. "
        "Return a JSON object with a styles array containing exactly one label "
        "per passage in order. Allowed labels: "
        + ", ".join(STYLES)
        + ". Prefer conversational when uncertain.\n\n"
        + json.dumps(
            [{"index": i, "text": text} for i, text in enumerate(passages)],
            ensure_ascii=False,
        )
    )
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config={"response_mime_type": "application/json"},
    )
    try:
        styles = json.loads(response.text or "")["styles"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Invalid narration delivery plan from Gemini") from exc
    if (
        not isinstance(styles, list)
        or len(styles) != len(passages)
        or any(not isinstance(style, str) or style not in STYLES for style in styles)
    ):
        raise RuntimeError("Narration delivery plan has missing or invalid styles")
    return [{"text": text, "style": style} for text, style in zip(passages, styles)]


def audio_samples(audio_path, ffmpeg, ffprobe):
    result = subprocess.run(
        [str(ffprobe), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)],
        check=True, capture_output=True, text=True,
    )
    duration = float(result.stdout.strip())
    if duration <= 0:
        raise ValueError("Original audio has no duration")
    starts = sorted({max(0.0, duration * fraction - 7.5) for fraction in (0.15, 0.5, 0.85)})
    samples = []
    for start in starts:
        result = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-ss", str(start),
             "-i", str(audio_path), "-t", "15", "-ac", "1", "-ar", "16000",
             "-f", "s16le", "pipe:1"],
            check=True, capture_output=True,
        )
        if not result.stdout:
            raise RuntimeError("Could not extract original audio sample")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(result.stdout)
        samples.append(types.Part.from_bytes(data=buffer.getvalue(), mime_type="audio/wav"))
    return samples


def detect_narrator_voice(client, model, audio_path, ffmpeg, ffprobe, voices):
    prompt = (
        "Listen to these samples from different points in one video. Identify "
        "the primary narrator, not incidental dialogue or background voices. "
        "Classify only the audible voice presentation, not the person's gender "
        "identity. Return JSON with a presentation field: masculine, feminine, "
        "or unknown. Use unknown if there is no clear primary narrator or the "
        "samples are ambiguous."
    )
    response = client.models.generate_content(
        model=model,
        contents=[prompt, *audio_samples(audio_path, ffmpeg, ffprobe)],
        config={
            "response_mime_type": "application/json",
            "response_json_schema": {
                "type": "object",
                "properties": {
                    "presentation": {
                        "type": "string",
                        "enum": ["masculine", "feminine", "unknown"],
                    },
                },
                "required": ["presentation"],
            },
        },
    )
    try:
        presentation = json.loads(response.text or "")["presentation"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"Invalid narrator voice analysis from Gemini ({type(exc).__name__}). "
            "Retry, or specify --voice Kore or --voice Charon to skip voice analysis."
        ) from exc
    if presentation not in ("masculine", "feminine", "unknown"):
        raise RuntimeError(
            "Invalid narrator voice presentation from Gemini. "
            "Retry, or specify --voice Kore or --voice Charon to skip voice analysis."
        )
    voice = voices["masculine"] if presentation == "masculine" else voices["feminine"]
    return presentation, voice
