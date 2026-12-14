import argparse
import hashlib
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai

from common import resolve_model_settings

ROOT = Path(__file__).resolve().parent.parent
CONFIG = resolve_model_settings(json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8")))

load_dotenv(ROOT / ".env")

API_KEY = os.getenv("GEMINI_API_KEY")
if not API_KEY:
    raise RuntimeError("GEMINI_API_KEY not found in .env")

client = genai.Client(api_key=API_KEY)

MODEL = CONFIG["models"]["translation"]
FALLBACK_MODEL = "gemini-3.1-flash-lite"
MAX_CHARS = 10000
PROMPT_VERSION = 2


def split_text(text, max_chars=MAX_CHARS):
    paragraphs = [p.strip() for p in text.splitlines() if p.strip()]
    chunks = []
    current = ""

    for paragraph in paragraphs:
        while len(paragraph) > max_chars:
            if current:
                chunks.append(current)
                current = ""

            split_at = paragraph.rfind("।", 0, max_chars)
            if split_at < max_chars // 2:
                split_at = paragraph.rfind(". ", 0, max_chars)
            if split_at < max_chars // 2:
                split_at = max_chars

            chunks.append(paragraph[:split_at].strip())
            paragraph = paragraph[split_at:].strip()

        candidate = f"{current}\n\n{paragraph}" if current else paragraph

        if len(candidate) > max_chars:
            chunks.append(current)
            current = paragraph
        else:
            current = candidate

    if current:
        chunks.append(current)

    return chunks


def translate_batch(text, batch_number, total_batches):
    prompt = f"""
You are an expert English/Hindi-to-Marathi literary translator.

Translate the following story excerpt into natural, fluent Marathi.

Rules:
1. Preserve the complete meaning and every story detail.
2. Do not summarize, shorten, or omit anything.
3. Use natural spoken Marathi suitable for narration.
4. Write primarily in Marathi Devanagari script.
5. Preserve character names and their consistency.
6. Translate dialogue naturally, retaining the speaker's personality.
7. Use common English words naturally when Marathi speakers would use them,
   but do not force English into every sentence. Prefer Devanagari spellings
   when they make pronunciation clearer.
9. Correct grammer and awkward phrasing.
9. Do not add explanations, headings, or translator comments.
10. Return only the translated Marathi text.

This is part {batch_number} of {total_batches}.
Maintain consistency with the surrounding story.

SOURCE TEXT:
{text}
"""

    global MODEL

    for model in (MODEL, FALLBACK_MODEL):
        for attempt in range(3):
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=prompt
                )

                result = (response.text or "").strip()
                if not result:
                    raise RuntimeError("Gemini returned an empty translation")

                return result

            except Exception as exc:
                error = str(exc).upper()

                if model == MODEL and model != FALLBACK_MODEL and (
                    "503" in error or "UNAVAILABLE" in error
                ):
                    MODEL = FALLBACK_MODEL
                    print(f"Primary model unavailable. Switching to {MODEL}")
                    break

                if attempt == 2:
                    raise

                time.sleep(3 * (attempt + 1))


def translate_file(input_path, output_dir=None):
    input_path = Path(input_path).expanduser().resolve()

    if not input_path.is_file():
        raise FileNotFoundError(input_path)

    source = input_path.read_text(encoding="utf-8").strip()
    if not source:
        raise ValueError("Input transcript is empty")

    output_dir = Path(output_dir).expanduser().resolve() if output_dir else ROOT / "data" / "translations"
    output_dir.mkdir(parents=True, exist_ok=True)

    stem = input_path.stem
    progress_path = output_dir / f"{stem}.progress.json"
    output_path = output_dir / f"{stem}_marathi.txt"

    chunks = split_text(source)
    source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()

    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if (
            progress.get("source") != str(input_path)
            or progress.get("source_hash") != source_hash
            or progress.get("prompt_version") != PROMPT_VERSION
            or progress.get("total") != len(chunks)
        ):
            raise RuntimeError(
                "Existing progress does not match this input or translation style. "
                "Rename or remove the old progress file before starting again."
            )
        translations = progress["translations"]
    else:
        translations = [""] * len(chunks)

    print(f"Model: {MODEL}")
    print(f"Translation batches: {len(chunks)}")

    for index, chunk in enumerate(chunks):
        if translations[index]:
            print(f"Batch {index + 1}/{len(chunks)} already completed; skipping")
            continue

        print(f"Translating batch {index + 1}/{len(chunks)}...")

        translations[index] = translate_batch(
            chunk, index + 1, len(chunks)
        )

        progress = {
            "source": str(input_path),
            "source_hash": source_hash,
            "prompt_version": PROMPT_VERSION,
            "model": MODEL,
            "total": len(chunks),
            "translations": translations
        }

        progress_path.write_text(
            json.dumps(progress, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

        print(f"Batch {index + 1} saved")

    output_path.write_text(
        "\n\n".join(translations),
        encoding="utf-8"
    )

    print("\nTranslation completed.")
    print(f"Output: {output_path}")
    print(f"Progress: {progress_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Translate an English/Hindi transcript into Marathi"
    )
    parser.add_argument("input", help="Path to the transcript TXT file")
    parser.add_argument("--output-dir", help="Directory for translation and progress files")
    args = parser.parse_args()

    translate_file(args.input, args.output_dir)
