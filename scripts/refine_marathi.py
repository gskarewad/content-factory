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
CONFIG = resolve_model_settings(json.loads(
    (ROOT / "config/settings.json").read_text(encoding="utf-8")
))

load_dotenv(ROOT / ".env")

API_KEY = os.getenv("GEMINI_API_KEY")
if not API_KEY:
    raise RuntimeError("GEMINI_API_KEY not found in .env")

client = genai.Client(api_key=API_KEY)

MODEL = CONFIG["models"]["refinement"]
MAX_CHARS = 10000
PROMPT_VERSION = 2


def split_text(text):
    paragraphs = [p.strip() for p in text.splitlines() if p.strip()]
    chunks = []
    current = ""

    for paragraph in paragraphs:
        while len(paragraph) > MAX_CHARS:
            if current:
                chunks.append(current)
                current = ""

            split_at = paragraph.rfind("।", 0, MAX_CHARS)
            if split_at < MAX_CHARS // 2:
                split_at = paragraph.rfind(". ", 0, MAX_CHARS)
            if split_at < MAX_CHARS // 2:
                split_at = MAX_CHARS

            chunks.append(paragraph[:split_at].strip())
            paragraph = paragraph[split_at:].strip()

        candidate = f"{current}\n\n{paragraph}" if current else paragraph

        if len(candidate) > MAX_CHARS:
            chunks.append(current)
            current = paragraph
        else:
            current = candidate

    if current:
        chunks.append(current)

    return chunks


def refine_batch(text, batch_number, total_batches):
    prompt = f"""
You are an experienced Marathi editor specialising in
natural spoken Marathi for story narration.

Edit and improve the following Marathi text.

IMPORTANT RULES:
1. Preserve the complete original meaning and story.
2. Do not summarize, shorten, or remove any information.
3. Make the language natural, fluent and conversational.
4. Correct grammar, sentence structure and awkward expressions.
5. Make dialogue sound natural when spoken aloud.
6. Maintain character names and terminology consistently.
7. Avoid overly formal or literary Marathi.
8. Do not introduce new events, facts or interpretations.
9. Keep the script primarily in Marathi Devanagari. Use familiar English words
   naturally where Marathi speakers would use them, without forcing them into
   every sentence. Prefer Devanagari spellings when pronunciation is clearer,
   and use names and terminology consistently.
10. Return only the refined Marathi text.

This is part {batch_number} of {total_batches}.
Maintain consistency with the rest of the story.

YOUTUBE CHANNEL PROMOTION REMOVAL:
- Remove channel introductions such as "Welcome to my channel" and channel names.
- Remove requests to like, share, subscribe, comment, or enable notifications.
- Remove promotional references asking viewers to visit or watch other videos on the channel.
- Remove greetings, sign-offs, and direct addresses to viewers that exist only for channel engagement.
- Remove equivalent promotional content even when expressed in Hindi or Marathi.
- When removing such content, make the surrounding narration flow naturally.
- Do NOT remove character dialogue, story narration, or audience references that are genuinely part of the story.


MARATHI TEXT:
{text}
"""

    retry_delays = (10, 20, 40, 60)
    for attempt in range(len(retry_delays) + 1):
        try:
            response = client.models.generate_content(
                model=MODEL,
                contents=prompt
            )

            result = (response.text or "").strip()
            if not result:
                raise RuntimeError("Gemini returned empty refined text")

            return result

        except genai.errors.ServerError as exc:
            if exc.code != 503 or attempt == len(retry_delays):
                raise
            delay = retry_delays[attempt]
            print(f"Refinement model unavailable (503); retrying in {delay}s.", flush=True)
            time.sleep(delay)


def refine_file(input_path, output_dir=None):
    input_path = Path(input_path).expanduser().resolve()

    if not input_path.is_file():
        raise FileNotFoundError(input_path)

    source = input_path.read_text(encoding="utf-8").strip()
    if not source:
        raise ValueError("Input Marathi script is empty")

    output_dir = Path(output_dir).expanduser().resolve() if output_dir else ROOT / "data" / "translations"
    output_dir.mkdir(parents=True, exist_ok=True)

    stem = input_path.stem
    progress_path = output_dir / f"{stem}.refine-progress.json"
    output_path = output_dir / f"{stem}_refined.txt"

    chunks = split_text(source)
    source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()

    if progress_path.exists():
        progress = json.loads(
            progress_path.read_text(encoding="utf-8")
        )

        if (
            progress.get("source") != str(input_path)
            or progress.get("source_hash") != source_hash
            or progress.get("prompt_version") != PROMPT_VERSION
            or progress.get("total") != len(chunks)
        ):
            raise RuntimeError(
                "Existing progress does not match this input or refinement style. "
                "Rename or remove the old progress file before restarting."
            )

        results = progress["results"]
    else:
        results = [""] * len(chunks)

    print(f"Refinement model: {MODEL}")
    print(f"Total batches: {len(chunks)}")

    for index, chunk in enumerate(chunks):
        if results[index]:
            print(f"Batch {index + 1} already completed; skipping")
            continue

        print(f"Refining batch {index + 1}/{len(chunks)}...")

        results[index] = refine_batch(
            chunk, index + 1, len(chunks)
        )

        progress = {
            "source": str(input_path),
            "source_hash": source_hash,
            "prompt_version": PROMPT_VERSION,
            "model": MODEL,
            "total": len(chunks),
            "results": results
        }

        progress_path.write_text(
            json.dumps(progress, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

        print(f"Batch {index + 1} saved")

    output_path.write_text(
        "\n\n".join(results),
        encoding="utf-8"
    )

    print("\nMarathi refinement completed.")
    print(f"Output: {output_path}")
    print(f"Progress: {progress_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Refine translated Marathi for natural narration"
    )
    parser.add_argument("input", help="Path to translated Marathi TXT file")
    parser.add_argument("--output-dir", help="Directory for refined text and progress files")
    args = parser.parse_args()

    refine_file(args.input, args.output_dir)
