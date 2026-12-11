import argparse
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_FILE = ROOT / "config/settings.json"

load_dotenv(ROOT / ".env")

parser = argparse.ArgumentParser(description="Generate story images using Gemini")
parser.add_argument("--source", required=True, help="Refined story text file")
parser.add_argument("--video-id", help="Unique video ID; inferred from filename if omitted")
parser.add_argument("--opening-chars", type=int, default=3000)
parser.add_argument("--prompt-model", default="gemini-3.5-flash")
parser.add_argument("--image-model", help="Override the configured Gemini image model")
parser.add_argument("--orientation", choices=["landscape", "portrait", "both"], default="both")
parser.add_argument("--image-backend", choices=["gemini", "local"],
                    help="Image backend; defaults to IMAGE_BACKEND env or images.backend in settings.json")
parser.add_argument("--generate", action="store_true", help="Actually generate images")
args = parser.parse_args()

source = Path(args.source).expanduser().resolve()
if not source.is_file():
    raise SystemExit(f"Source file not found: {source}")

match = re.search(r"_([A-Za-z0-9-]+)_marathi_refined$", source.stem)
video_id = args.video_id or (match.group(1) if match else source.stem)

story = source.read_text(encoding="utf-8").strip()
if not story:
    raise SystemExit("Source story is empty.")

opening = story[:args.opening_chars]
out_dir = ROOT / "data/images" / video_id
out_dir.mkdir(parents=True, exist_ok=True)

settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
image_api_key = os.environ.get("GEMINI_KEY_IMAGE") or os.environ.get("GEMINI_API_KEY")
if not image_api_key:
    raise SystemExit("Set GEMINI_KEY_IMAGE (or GEMINI_API_KEY as a fallback) in .env.")
client = genai.Client(api_key=image_api_key)

images_cfg = settings.get("images", {})
backend = args.image_backend or os.environ.get("IMAGE_BACKEND") or images_cfg.get("backend", "gemini")
if backend not in ("gemini", "local"):
    raise SystemExit(f"Unknown image backend: {backend}")
image_model_name = (
    images_cfg.get("model", "local") if backend == "local"
    else args.image_model or images_cfg.get("gemini_model", "nano-banana-pro-preview")
)

prompt_file = out_dir / "visual_prompt.txt"
metadata_file = out_dir / "image-generation.json"

story_metadata_file = out_dir / "story_metadata.json"

story_metadata = {}
if story_metadata_file.exists():
    try:
        story_metadata = json.loads(story_metadata_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        story_metadata = {}

if prompt_file.exists() and story_metadata.get("marathi_title"):
    visual_prompt = prompt_file.read_text(encoding="utf-8").strip()
    marathi_title = story_metadata["marathi_title"]
    print(f"Using existing visual prompt: {prompt_file}")
    print(f"Using existing Marathi title: {marathi_title}")
else:
    instruction = f"""
You are a Marathi story editor and cinematic visual development artist.

Read the Marathi story opening below and return a JSON object with exactly
these two string fields:

1. marathi_title:
   - Create one catchy, emotionally engaging Marathi title in Devanagari.
   - Base it on the actual story, not a literal translation.
   - Keep it concise, ideally 5 to 12 Marathi words.
   - Make it intriguing without misleading clickbait.
   - Return only the title, without quotation marks or explanations.

2. visual_prompt:
   - Write ONE detailed, self-contained image-generation prompt in English.
   - Identify the main character, setting, time period and central dramatic situation.
   - Create a compelling cinematic scene that accurately represents the story.
   - Make the main character visually distinctive and keep the scene coherent.
   - Use realistic, premium cinematic photography, natural lighting and rich detail.
   - Compose the scene so it can be adapted to both landscape and portrait formats.
   - No words, captions, logos, watermarks, borders or UI elements.
   - Do not invent unrelated characters or events.

Return valid JSON only.

MARATHI STORY OPENING:
{opening}
"""
    response = client.models.generate_content(
        model=args.prompt_model,
        contents=instruction,
        config=types.GenerateContentConfig(response_mime_type="application/json")
    )

    try:
        result = json.loads(response.text or "")
        marathi_title = result["marathi_title"].strip()
        visual_prompt = result["visual_prompt"].strip()
    except (json.JSONDecodeError, KeyError, AttributeError, TypeError):
        raise SystemExit("AI did not return valid JSON with marathi_title and visual_prompt.")

    if not marathi_title or not visual_prompt:
        raise SystemExit("AI returned an empty Marathi title or visual prompt.")

    prompt_file.write_text(visual_prompt + "\n", encoding="utf-8")
    story_metadata = {
        "video_id": video_id,
        "marathi_title": marathi_title,
        "title_language": "mr",
        "title_source": "refined_marathi_story",
        "prompt_model": args.prompt_model
    }
    story_metadata_file.write_text(
        json.dumps(story_metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )
    print(f"Visual prompt saved: {prompt_file}")
    print(f"Marathi title saved: {story_metadata_file}")

print("\n--- GENERATED VISUAL PROMPT ---")
print(visual_prompt)
print("-------------------------------")

metadata = {
    "video_id": video_id,
    "source": str(source),
    "prompt_model": args.prompt_model,
    "image_backend": backend,
    "image_model": image_model_name,
    "opening_characters_used": len(opening),
    "visual_prompt_file": str(prompt_file),
    "images": {}
}

if not args.generate:
    print("\nPrompt-only mode. Review the prompt before generating images.")
    metadata_file.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    raise SystemExit(0)

orientations = {
    "landscape": ("16:9", "Wide cinematic landscape composition. Keep the main subject clearly visible."),
    "portrait": ("9:16", "Vertical cinematic portrait composition. Keep the main subject clearly visible.")
}

selected = orientations if args.orientation == "both" else {
    args.orientation: orientations[args.orientation]
}

local_generator = None

for index, (orientation, (ratio, composition)) in enumerate(selected.items()):
    image_path = out_dir / f"{orientation}.png"

    if image_path.exists() and image_path.stat().st_size > 0:
        print(f"Skipping existing image: {image_path}")
        metadata["images"][orientation] = str(image_path)
        continue

    print(f"\nGenerating {orientation} image ({ratio}) with {backend} backend...")

    if backend == "local":
        if local_generator is None:
            from local_image import LocalImageGenerator
            local_generator = LocalImageGenerator(images_cfg)
        local_prompt = f"{visual_prompt}\n\n{composition} No text, captions, logos or watermarks."
        local_generator.generate(local_prompt, orientation, image_path, seed_offset=index)
        metadata["images"][orientation] = str(image_path)
        metadata_file.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        print(f"Saved: {image_path}")
        continue

    image_prompt = f"""
{visual_prompt}

COMPOSITION:
{composition}

Aspect ratio: {ratio}.
Create a complete, edge-to-edge image. Do not add text or typography.
"""

    response = client.models.generate_content(
        model=image_model_name,
        contents=image_prompt,
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(aspect_ratio=ratio)
        )
    )

    saved = False
    for part in response.parts or []:
        if part.inline_data is not None:
            part.as_image().save(str(image_path))
            saved = True
            break

    if not saved:
        raise RuntimeError(f"No image returned for {orientation}.")

    metadata["images"][orientation] = str(image_path)
    metadata_file.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(f"Saved: {image_path}")

print(f"\nImage stage completed. Output folder: {out_dir}")
