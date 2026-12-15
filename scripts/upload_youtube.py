#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError, ResumableUploadError
from googleapiclient.http import MediaFileUpload

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from youtube_auth import (
    get_authorized_channel,
    load_credentials,
    print_channel_info,
    verify_expected_channel,
)
from common import resolve_model_settings

ROOT = SCRIPTS_DIR.parent
SETTINGS_FILE = ROOT / "config" / "settings.json"
RETRIABLE_STATUS_CODES = {500, 502, 503, 504}
CHUNK_SIZE = 8 * 1024 * 1024
MAX_DESCRIPTION_CHARS = 5000
DEFAULT_DESCRIPTION_LINES = 8
PART_FILE_RE = re.compile(r"^part-(\d+)\.mp4$")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_json(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_json_if_exists(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def sanitize_youtube_text(text: str) -> str:
    """Remove angle brackets rejected by the YouTube Data API."""
    return text.replace("<", "").replace(">", "")


def truncate_title(base: str, suffix: str = "", limit: int = 100) -> str:
    """Sanitize and fit title + suffix within YouTube's 100-character limit."""
    clean = " ".join(sanitize_youtube_text(base).split())
    clean_suffix = sanitize_youtube_text(suffix)
    max_base = limit - len(clean_suffix)
    if max_base <= 0:
        return clean_suffix[:limit]

    if len(clean) <= max_base:
        return f"{clean}{clean_suffix}"

    if max_base <= 3:
        return f"{clean[:max_base]}{clean_suffix}"

    cut = clean[: max_base - 3].rsplit(" ", 1)[0].strip()
    if len(cut) < max_base // 2:
        cut = clean[: max_base - 3].strip()
    return f"{cut}...{clean_suffix}"


def bilingual_title(marathi: str, english: str, suffix: str = "") -> str:
    marathi = " ".join(sanitize_youtube_text(marathi).split())
    english = " ".join(sanitize_youtube_text(english).split())
    suffix = sanitize_youtube_text(suffix)
    if not marathi or not english:
        raise ValueError("Both Marathi and English titles are required.")
    available = 100 - len(" | ") - len(suffix)
    if available < 8:
        raise ValueError("The part label leaves insufficient room for a bilingual title.")
    marathi_limit = min(len(marathi), available // 2)
    english_limit = min(len(english), available - marathi_limit)
    marathi_limit = min(len(marathi), available - english_limit)

    def shorten(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        end = limit - 3
        while end > 0 and (unicodedata.category(text[end]).startswith("M")
                           or text[end - 1] in ("\u094d", "\u200c", "\u200d")):
            end -= 1
        if end == 0:
            raise ValueError("Title cannot be shortened without splitting a character.")
        prefix = text[:end].rstrip()
        word_boundary = prefix.rfind(" ")
        if word_boundary >= end // 2:
            prefix = prefix[:word_boundary].rstrip()
        return f"{prefix}..."

    return f"{shorten(marathi, marathi_limit)} | {shorten(english, english_limit)}{suffix}"


def translate_title(marathi: str, model: str) -> str:
    from dotenv import load_dotenv
    from google import genai
    from google.genai import types

    load_dotenv(ROOT / ".env")
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required to translate the video title.")
    with genai.Client(api_key=key) as client:
        response = client.models.generate_content(
            model=model,
            contents=("Translate this Marathi video title into concise natural English, preserving its meaning. "
                      "Return a JSON object with one string field, english_title; no explanations.\n\n" + marathi),
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
    try:
        result = json.loads(response.text or "")
        title = result["english_title"]
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError("Gemini returned an invalid English title.") from error
    if not isinstance(title, str) or not sanitize_youtube_text(title).strip():
        raise RuntimeError("Gemini returned an empty English title.")
    return title.strip()


def load_english_title(video_id: str, marathi: str, settings: dict, dry_run: bool) -> str:
    metadata_path = ROOT / "data" / "images" / video_id / "story_metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
    is_original = metadata.get("marathi_title") == marathi
    english = metadata.get("english_title")
    if (is_original and metadata.get("english_title_source") == marathi
            and isinstance(english, str) and sanitize_youtube_text(english).strip()):
        return english.strip()
    model = settings.get("models", {}).get("translation")
    if not isinstance(model, str) or not model.strip():
        raise RuntimeError("models.translation must be configured to translate the video title.")
    print("Translating the Marathi video title into English...", flush=True)
    english = translate_title(marathi, model)
    if is_original and not dry_run:
        metadata["english_title"] = english
        metadata["english_title_source"] = marathi
        save_json(metadata, metadata_path)
    return english


def truncate_description(text: str, limit: int = MAX_DESCRIPTION_CHARS) -> str:
    """Sanitize and fit description text within YouTube's 5000-character limit."""
    clean = sanitize_youtube_text(text).strip()
    if len(clean) <= limit:
        return clean
    if limit <= 3:
        return clean[:limit]

    cut = clean[: limit - 3].rsplit("\n", 1)[0].strip()
    if len(cut) < limit // 2:
        cut = clean[: limit - 3].rsplit(" ", 1)[0].strip()
    if len(cut) < limit // 2:
        cut = clean[: limit - 3].strip()
    return f"{cut}..."


def load_story_title(video_id: str, override_title: str | None) -> str:
    """Load marathi_title from data/images/<video_id>/story_metadata.json unless overridden."""
    if override_title is not None:
        if not sanitize_youtube_text(override_title).strip():
            raise SystemExit("--title must not be empty.")
        return override_title.strip()

    story_metadata_path = ROOT / "data" / "images" / video_id / "story_metadata.json"
    if story_metadata_path.is_file():
        data = load_json_if_exists(story_metadata_path)
        title = (data.get("marathi_title") or "").strip()
        if title:
            return title

    raise SystemExit(
        f"marathi_title not found in {story_metadata_path}. "
        "Pass --title explicitly or run image/metadata generation first."
    )


def find_refined_marathi_path(video_id: str, job_data: dict) -> Path:
    """Locate the refined Marathi text file for the given video ID."""
    job_refined = job_data.get("outputs", {}).get("refinement")
    if job_refined:
        candidate = Path(job_refined)
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate

    translations_dir = ROOT / "data" / "translations"
    matches = sorted(translations_dir.glob(f"*_{video_id}_marathi_refined.txt"))
    exact = translations_dir / f"{video_id}_marathi_refined.txt"
    if exact.is_file():
        matches.append(exact)

    for path in matches:
        if path.is_file() and path.stat().st_size > 0:
            return path

    raise SystemExit(
        f"Refined Marathi text not found for video ID '{video_id}' in {translations_dir}. "
        "Run refinement first so the description can be built."
    )


def load_refined_description_excerpt(
    video_id: str,
    job_data: dict,
    line_count: int = DEFAULT_DESCRIPTION_LINES,
) -> str:
    """Read the first 5-10 non-empty lines from the Marathi refined script."""
    refined_path = find_refined_marathi_path(video_id, job_data)
    text = refined_path.read_text(encoding="utf-8")
    non_empty_lines = [line.strip() for line in text.splitlines() if line.strip()]

    if not non_empty_lines:
        raise SystemExit(f"Refined Marathi text file is empty: {refined_path}")

    # If the file has very few newline-separated blocks (e.g. one large paragraph),
    # split by Devanagari/Latin sentence endings so the excerpt still spans multiple lines.
    if len(non_empty_lines) < 5:
        sentences = [
            part.strip()
            for part in re.split(r"(?<=[।.!?])\s+", " ".join(non_empty_lines))
            if part.strip()
        ]
        if len(sentences) > len(non_empty_lines):
            non_empty_lines = sentences

    excerpt_lines = non_empty_lines[:line_count]
    return truncate_description("\n".join(excerpt_lines))


def build_portrait_description(excerpt: str, main_video_url: str | None) -> str:
    """Build a Shorts description with a link to the main video plus the Marathi excerpt."""
    if main_video_url:
        link_header = f"पूर्ण कथा येथे पहा (Watch full story): {main_video_url}"
        combined = f"{link_header}\n\n{excerpt}" if excerpt else link_header
        return truncate_description(combined)
    return truncate_description(excerpt)


def discover_portrait_parts(video_dir: Path) -> list[tuple[int, Path]]:
    """Return ordered (part_number, file_path) tuples for available vertical videos."""
    portrait_dir = video_dir / "portrait"
    manifest_path = portrait_dir / "manifest.json"

    if manifest_path.is_file() and manifest_path.stat().st_size > 0:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        parts = manifest.get("parts", [])
        discovered = []
        for part in parts:
            part_num = int(part["part_number"])
            part_path = portrait_dir / part["filename"]
            if not part_path.is_file() or part_path.stat().st_size == 0:
                raise SystemExit(f"Missing portrait part listed in manifest: {part_path}")
            discovered.append((part_num, part_path))
        return discovered

    if not portrait_dir.is_dir():
        return []

    numbered_parts = []
    for path in portrait_dir.iterdir():
        match = PART_FILE_RE.match(path.name)
        if match and path.is_file() and path.stat().st_size > 0:
            numbered_parts.append((int(match.group(1)), path))
    return sorted(numbered_parts, key=lambda entry: entry[0])


def build_upload_items(
    video_id: str,
    target_formats: list[str],
    base_title: str,
    description_excerpt: str,
    explicit_format: str | None,
    set_thumbnail: bool,
) -> list[dict]:
    items = []
    video_dir = ROOT / "data" / "video" / video_id

    if "landscape" in target_formats:
        landscape_path = video_dir / "landscape.mp4"
        if landscape_path.is_file() and landscape_path.stat().st_size > 0:
            thumb_path = ROOT / "data" / "images" / video_id / "landscape.png"
            items.append({
                "key": "landscape",
                "kind": "landscape",
                "file": landscape_path,
                "title": truncate_title(base_title),
                "description": truncate_description(description_excerpt),
                "thumbnail": thumb_path if (set_thumbnail and thumb_path.is_file()) else None,
            })
        elif explicit_format == "landscape":
            raise SystemExit(f"Landscape video not found or empty: {landscape_path}")

    if "portrait" in target_formats:
        portrait_parts = discover_portrait_parts(video_dir)
        if portrait_parts:
            for part_num, part_path in portrait_parts:
                items.append({
                    "key": f"portrait_{'short' if part_path.name.startswith('short-') else 'part'}_{part_num}",
                    "kind": "portrait",
                    "part_number": part_num,
                    "file": part_path,
                    "title": truncate_title(base_title, suffix=f" | Part {part_num}"),
                    "description": description_excerpt,
                    "thumbnail": None,
                })
        elif explicit_format == "portrait":
            raise SystemExit(f"No portrait videos found in: {video_dir / 'portrait'}")

    if not items:
        raise SystemExit(
            f"No generated videos found for {video_id} in {video_dir}. "
            "Render landscape or portrait videos first."
        )

    return items


def get_main_video_url(record: dict) -> str | None:
    """Return the canonical watch URL for the uploaded landscape video if present."""
    landscape_entry = record.get("uploads", {}).get("landscape", {})
    yt_id = landscape_entry.get("youtube_video_id")
    if yt_id:
        return f"https://www.youtube.com/watch?v={yt_id}"
    url = landscape_entry.get("url")
    return url or None


def validate_short_uploads(items: list[dict], record: dict, force: bool) -> None:
    uploads = record.get("uploads", {})
    pending = [item for item in items if item["kind"] == "portrait"
               and (force or not uploads.get(item["key"], {}).get("youtube_video_id"))]
    if pending and not get_main_video_url(record) and not any(item["kind"] == "landscape" for item in items):
        raise SystemExit("Upload the generated landscape video before uploading Shorts.")
    if not force:
        for item in items:
            if not item["key"].startswith("portrait_short_"):
                continue
            existing = uploads.get(item["key"], {})
            if existing.get("youtube_video_id") and existing.get("file_sha256") != file_sha256(item["file"]):
                raise SystemExit(f"{item['file']} changed since upload; use --force to re-upload.")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_timezone(tz_name: str):
    """Return a tzinfo object for tz_name with an IST fallback if tzdata is absent."""
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        if tz_name in ("Asia/Kolkata", "Asia/Calcutta", "IST"):
            return timezone(timedelta(hours=5, minutes=30), name="IST")
        raise SystemExit(f"Unknown timezone '{tz_name}': {exc}") from exc


def parse_start_datetime(start_override: str | None, schedule_cfg: dict) -> datetime:
    """Resolve the first Short's scheduled publish datetime in the configured timezone."""
    tz_name = str(schedule_cfg.get("timezone", "Asia/Kolkata"))
    tz = resolve_timezone(tz_name)

    if start_override and start_override.strip():
        raw = start_override.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise SystemExit(
                f"Invalid --shorts-start value '{start_override}'. "
                "Use YYYY-MM-DD HH:MM (e.g. '2026-12-08 12:00') or ISO 8601 format."
            ) from exc
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)

    days_ahead = int(schedule_cfg.get("days_ahead", 1))
    start_time_str = str(schedule_cfg.get("start_time", "12:00")).strip()
    try:
        parts = [int(p) for p in start_time_str.split(":")]
        if len(parts) not in (2, 3):
            raise ValueError
        start_clock = dt_time(*parts)
    except ValueError as exc:
        raise SystemExit(
            f"Invalid shorts_schedule.start_time '{start_time_str}' in settings.json (expected HH:MM)."
        ) from exc

    target_date = datetime.now(tz).date() + timedelta(days=days_ahead)
    return datetime.combine(target_date, start_clock, tzinfo=tz)


def is_upload_limit_error(exc: HttpError) -> bool:
    """Return True when YouTube rejects an upload due to daily upload/quota limits."""
    text = f"{exc} {getattr(exc, 'content', '')} {getattr(exc, 'error_details', '')}"
    return (
        "uploadLimitExceeded" in text
        or "quotaExceeded" in text
        or "exceeded the number of videos" in text
    )


def apply_shorts_schedule(
    items: list[dict],
    start_dt: datetime,
    interval_hours: float,
    uploads_record: dict | None = None,
    force: bool = False,
) -> None:
    """Attach UTC publishAt timestamps (+interval_hours) to remaining portrait Shorts items."""
    now_utc = datetime.now(timezone.utc)
    uploads = uploads_record or {}
    tz = start_dt.tzinfo

    # If earlier Shorts were already uploaded with a schedule still in the future,
    # start remaining Shorts after the latest scheduled slot so times never collide.
    effective_start = start_dt
    if not force:
        latest_existing: datetime | None = None
        for key, entry in uploads.items():
            if not key.startswith(("portrait_part_", "portrait_short_")) or not entry.get("youtube_video_id"):
                continue
            raw_pub = entry.get("publish_at_local") or entry.get("publish_at")
            if not raw_pub:
                continue
            try:
                parsed = datetime.fromisoformat(raw_pub[:-1] + "+00:00" if raw_pub.endswith("Z") else raw_pub)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                parsed_local = parsed.astimezone(tz) if tz else parsed
                if latest_existing is None or parsed_local > latest_existing:
                    latest_existing = parsed_local
            except ValueError:
                continue
        if latest_existing is not None:
            next_slot = latest_existing + timedelta(hours=interval_hours)
            if next_slot > effective_start:
                effective_start = next_slot

    pending_slot = 0
    for item in items:
        if item["kind"] != "portrait":
            continue
        existing = uploads.get(item["key"], {})
        will_upload = force or not existing.get("youtube_video_id")
        if not will_upload:
            continue

        publish_local = effective_start + timedelta(hours=interval_hours * pending_slot)
        publish_utc = publish_local.astimezone(timezone.utc)
        pending_slot += 1

        if publish_utc <= now_utc:
            raise SystemExit(
                f"Scheduled publish time for {item['key']} ({publish_local.isoformat()}) is in the past. "
                "Pass a future --shorts-start time or adjust youtube.shorts_schedule in config/settings.json."
            )
        item["publish_at_local"] = publish_local.isoformat()
        item["publish_at_display"] = publish_local.strftime("%Y-%m-%d %H:%M %Z")
        item["publish_at"] = publish_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def resumable_upload(
    youtube,
    file_path: Path,
    title: str,
    description: str,
    category_id: str,
    privacy_status: str,
    language: str,
    made_for_kids: bool = False,
    age_restricted: bool = False,
    paid_promotion: bool = False,
    contains_synthetic_media: bool = True,
    publish_at: str | None = None,
) -> str:
    """Upload a video via resumable upload and return the YouTube video ID.

    Tags are intentionally omitted from snippet so channel upload defaults apply.
    """
    if publish_at and privacy_status != "private":
        raise SystemExit("Scheduled publishing (publishAt) requires privacyStatus='private'.")

    parts = ["snippet", "status", "paidProductPlacementDetails"]
    status_body = {
        "privacyStatus": privacy_status,
        "selfDeclaredMadeForKids": made_for_kids,
        "containsSyntheticMedia": contains_synthetic_media,
    }
    if publish_at:
        status_body["publishAt"] = publish_at

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "categoryId": category_id,
            "defaultLanguage": language,
            "defaultAudioLanguage": language,
        },
        "status": status_body,
        "paidProductPlacementDetails": {
            "hasPaidProductPlacement": paid_promotion,
        },
    }
    if age_restricted:
        parts.append("contentDetails")
        body["contentDetails"] = {
            "contentRating": {
                "ytRating": "ytAgeRestricted",
            }
        }

    media = MediaFileUpload(
        str(file_path),
        mimetype="video/mp4",
        chunksize=CHUNK_SIZE,
        resumable=True,
    )

    request = youtube.videos().insert(
        part=",".join(parts),
        body=body,
        media_body=media,
    )

    response = None
    retry = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                print(f"  Upload progress: {int(status.progress() * 100)}%", flush=True)
            retry = 0
        except HttpError as exc:
            if exc.resp.status not in RETRIABLE_STATUS_CODES or retry >= 5:
                raise
            retry += 1
            sleep_seconds = 2 ** retry
            print(f"  Retriable HTTP {exc.resp.status}; retrying in {sleep_seconds}s...", flush=True)
            time.sleep(sleep_seconds)
        except OSError as exc:
            if retry >= 5:
                raise
            retry += 1
            sleep_seconds = 2 ** retry
            print(f"  Network error ({exc}); retrying in {sleep_seconds}s...", flush=True)
            time.sleep(sleep_seconds)

    youtube_video_id = response.get("id")
    if not youtube_video_id:
        raise RuntimeError(f"YouTube API did not return a video ID: {response}")
    return youtube_video_id


def try_upload_thumbnail(youtube, youtube_video_id: str, thumbnail_path: Path) -> bool:
    try:
        youtube.thumbnails().set(
            videoId=youtube_video_id,
            media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/png"),
        ).execute()
        return True
    except HttpError as exc:
        print(
            f"  Warning: Thumbnail upload skipped/failed (HTTP {exc.resp.status}). "
            "Custom thumbnails require a verified YouTube channel.",
            flush=True,
        )
        return False


def parse_args(youtube_cfg: dict, default_language: str) -> argparse.Namespace:
    default_desc_lines = int(youtube_cfg.get("description_lines", DEFAULT_DESCRIPTION_LINES))
    parser = argparse.ArgumentParser(
        description="Upload generated landscape and portrait videos to YouTube."
    )
    parser.add_argument("--video-id", required=True, help="Source YouTube video ID in data/video/<video-id>")
    parser.add_argument(
        "--format",
        choices=["all", "landscape", "portrait"],
        default=None,
        help="Which generated format(s) to upload (defaults to config/settings.json youtube.formats)",
    )
    parser.add_argument(
        "--privacy",
        choices=["private", "unlisted", "public"],
        default=youtube_cfg.get("privacy_status", "private"),
        help="YouTube privacy status (default: private)",
    )
    parser.add_argument(
        "--category-id",
        default=str(youtube_cfg.get("category_id", "24")),
        help="YouTube category ID (default: 24 Entertainment)",
    )
    parser.add_argument(
        "--language",
        default=youtube_cfg.get("default_language", default_language),
        help="Video metadata language code (default: mr)",
    )
    parser.add_argument("--title", help="Use this upload title without generating or translating it")
    parser.add_argument(
        "--description-lines",
        type=int,
        default=default_desc_lines,
        help=f"Number of lines from Marathi refined text to include in description (default: {default_desc_lines})",
    )
    parser.add_argument(
        "--made-for-kids",
        action=argparse.BooleanOptionalAction,
        default=bool(youtube_cfg.get("made_for_kids", False)),
        help="Declare whether video is made for kids (default: false)",
    )
    parser.add_argument(
        "--age-restricted",
        action=argparse.BooleanOptionalAction,
        default=bool(youtube_cfg.get("age_restricted", False)),
        help="Apply YouTube 18+ age restriction (default: false)",
    )
    parser.add_argument(
        "--paid-promotion",
        action=argparse.BooleanOptionalAction,
        default=bool(youtube_cfg.get("paid_promotion", False)),
        help="Declare paid product placement / promotion (default: false)",
    )
    parser.add_argument(
        "--synthetic-media",
        action=argparse.BooleanOptionalAction,
        default=bool(youtube_cfg.get("contains_synthetic_media", True)),
        help="Declare altered or synthetic / AI content (default: true)",
    )
    schedule_cfg = youtube_cfg.get("shorts_schedule", {})
    parser.add_argument(
        "--schedule-shorts",
        action=argparse.BooleanOptionalAction,
        default=bool(schedule_cfg.get("enabled", True)),
        help="Schedule portrait Shorts to go public sequentially starting from --shorts-start (default: true)",
    )
    parser.add_argument(
        "--shorts-start",
        default=None,
        help="First Short publish datetime in configured timezone (e.g. '2026-12-08 12:00'; default: tomorrow 12:00 IST)",
    )
    parser.add_argument(
        "--shorts-interval-hours",
        type=float,
        default=float(schedule_cfg.get("interval_hours", 1)),
        help="Hours between consecutive scheduled Shorts (default: 1)",
    )
    parser.add_argument(
        "--expected-channel-id",
        default=youtube_cfg.get("expected_channel_id") or None,
        help="Abort if authorized channel ID does not match this value",
    )
    parser.add_argument(
        "--expected-channel",
        default=youtube_cfg.get("expected_channel") or None,
        help="Abort if authorized channel title/handle does not contain this text",
    )
    parser.add_argument("--no-thumbnail", action="store_true", help="Do not upload custom thumbnail")
    parser.add_argument("--dry-run", action="store_true", help="Verify channel and print upload plan without uploading")
    parser.add_argument("--force", action="store_true", help="Re-upload even if already recorded in youtube-upload.json")
    return parser.parse_args()


def main() -> None:
    settings = resolve_model_settings(load_json_if_exists(SETTINGS_FILE))
    youtube_cfg = settings.get("youtube", {})
    default_language = settings.get("output", {}).get("language", "mr")
    args = parse_args(youtube_cfg, default_language)

    if args.description_lines < 1:
        raise SystemExit("--description-lines must be at least 1.")
    if args.shorts_interval_hours <= 0:
        raise SystemExit("--shorts-interval-hours must be greater than 0.")

    if args.format is None:
        target_formats = youtube_cfg.get("formats", ["landscape", "portrait"])
    elif args.format == "all":
        target_formats = ["landscape", "portrait"]
    else:
        target_formats = [args.format]

    credentials = load_credentials()
    youtube = build("youtube", "v3", credentials=credentials)
    channel = get_authorized_channel(youtube, args.expected_channel_id, args.expected_channel)
    print_channel_info(channel)
    verify_expected_channel(channel, args.expected_channel_id, args.expected_channel)

    base_title = load_story_title(args.video_id, args.title)
    job_data = load_json_if_exists(ROOT / "data" / "jobs" / f"{args.video_id}.json")
    description_excerpt = load_refined_description_excerpt(
        video_id=args.video_id,
        job_data=job_data,
        line_count=args.description_lines,
    )

    items = build_upload_items(
        video_id=args.video_id,
        target_formats=target_formats,
        base_title=base_title,
        description_excerpt=description_excerpt,
        explicit_format=args.format,
        set_thumbnail=not args.no_thumbnail,
    )

    upload_record_path = ROOT / "data" / "video" / args.video_id / "youtube-upload.json"
    record = load_json_if_exists(upload_record_path)
    record["video_id"] = args.video_id
    record["channel_id"] = channel["id"]
    record["channel_title"] = channel["title"]
    record["base_title"] = base_title
    record.setdefault("uploads", {})

    validate_short_uploads(items, record, args.force)

    pending = [item for item in items
               if args.force or not record["uploads"].get(item["key"], {}).get("youtube_video_id")]
    if pending and args.title is None:
        english_title = load_english_title(args.video_id, base_title, settings, args.dry_run)
        for item in pending:
            suffix = f" | Part {item['part_number']}" if item["kind"] == "portrait" else ""
            item["title"] = bilingual_title(base_title, english_title, suffix)
        record["english_title"] = english_title
    elif pending:
        record.pop("english_title", None)

    if args.schedule_shorts and any(item["kind"] == "portrait" for item in items):
        if args.privacy != "private":
            raise SystemExit(
                "Scheduled Shorts require --privacy private (YouTube API only supports publishAt on private videos). "
                "Use --no-schedule-shorts if you want immediate non-private uploads."
            )
        schedule_cfg = youtube_cfg.get("shorts_schedule", {})
        shorts_start = parse_start_datetime(args.shorts_start, schedule_cfg)
        apply_shorts_schedule(
            items,
            shorts_start,
            args.shorts_interval_hours,
            uploads_record=record["uploads"],
            force=args.force,
        )

    print(f"{'Upload title' if args.title is not None else 'Story Marathi title'}: {base_title}")
    print(
        f"\nUpload plan ({len(items)} video(s), privacy={args.privacy}, tags=channel defaults, "
        f"made_for_kids={args.made_for_kids}, age_restricted={args.age_restricted}, "
        f"paid_promotion={args.paid_promotion}, synthetic_media={args.synthetic_media}):"
    )

    has_landscape_in_plan = any(item["kind"] == "landscape" for item in items)
    preview_main_url = get_main_video_url(record) or (
        "https://www.youtube.com/watch?v=<MAIN_VIDEO_ID>" if has_landscape_in_plan else None
    )
    for item in items:
        existing = record["uploads"].get(item["key"])
        already_done = not args.force and bool(existing and existing.get("youtube_video_id"))
        if already_done:
            print(
                f"  - [SKIP] [{item['key']}] {item['file'].name} -> "
                f"already uploaded ({existing.get('url')})"
            )
            continue

        preview_desc = (
            build_portrait_description(item["description"], preview_main_url)
            if item["kind"] == "portrait"
            else item["description"]
        )
        first_line = preview_desc.splitlines()[0] if preview_desc else ""
        schedule_note = (
            f" | publishAt: {item['publish_at_display']} ({item['publish_at']})"
            if item.get("publish_at")
            else ""
        )
        print(
            f"  - [UPLOAD] [{item['key']}] {item['file'].name} -> \"{item['title']}\""
            f"{schedule_note} (desc starts: {first_line[:70]}...)"
        )

    if args.dry_run:
        print("\nDry run complete. Nothing was uploaded.")
        return

    if any(item["kind"] == "portrait" for item in items):
        print(
            "After upload, add the full video as Related Video for each Short in YouTube Studio. "
            "This requires advanced features and a public or unlisted full video.",
            flush=True,
        )

    for index, item in enumerate(items, 1):
        key = item["key"]
        existing = record["uploads"].get(key)
        if not args.force and existing and existing.get("youtube_video_id"):
            print(
                f"\n[{index}/{len(items)}] Skipping {key}: already uploaded "
                f"({existing.get('url')})"
            )
            continue

        if item["kind"] == "portrait":
            main_video_url = get_main_video_url(record)
            if not main_video_url:
                raise SystemExit("Upload the generated landscape video before uploading Shorts.")
            description = build_portrait_description(item["description"], main_video_url)
        else:
            description = item["description"]

        schedule_msg = f" (scheduled: {item['publish_at_display']})" if item.get("publish_at") else ""
        print(f"\n[{index}/{len(items)}] Uploading {item['file']} as \"{item['title']}\"{schedule_msg}...", flush=True)
        try:
            yt_id = resumable_upload(
                youtube=youtube,
                file_path=item["file"],
                title=item["title"],
                description=description,
                category_id=args.category_id,
                privacy_status=args.privacy,
                language=args.language,
                made_for_kids=args.made_for_kids,
                age_restricted=args.age_restricted,
                paid_promotion=args.paid_promotion,
                contains_synthetic_media=args.synthetic_media,
                publish_at=item.get("publish_at"),
            )
        except (ResumableUploadError, HttpError) as exc:
            remaining_keys = [
                pending["key"]
                for pending in items[index - 1:]
                if args.force or not (record["uploads"].get(pending["key"]) or {}).get("youtube_video_id")
            ]
            record["pending_keys"] = remaining_keys
            record["last_error"] = str(exc)
            record["updated_at"] = now()
            if is_upload_limit_error(exc):
                record["status"] = "partial_upload_limit"
                save_json(record, upload_record_path)
                uploaded_count = sum(1 for entry in record["uploads"].values() if entry.get("youtube_video_id"))
                print(
                    f"\nStopped at {key}: YouTube daily upload limit reached (uploadLimitExceeded).\n"
                    f"Saved progress ({uploaded_count} uploaded so far) to: {upload_record_path}\n"
                    f"Remaining ({len(remaining_keys)}): {', '.join(remaining_keys)}\n"
                    "Wait for the daily limit to reset (typically ~24 hours, or enable Intermediate/Advanced "
                    "features in YouTube Studio), then re-run:\n"
                    f"  ./venv/bin/python scripts/upload_youtube.py --video-id {args.video_id}",
                    file=sys.stderr,
                    flush=True,
                )
                raise SystemExit(2)
            record["status"] = "failed"
            save_json(record, upload_record_path)
            raise

        thumb_ok = False
        if item["thumbnail"] is not None:
            thumb_ok = try_upload_thumbnail(youtube, yt_id, item["thumbnail"])

        url = (
            f"https://youtube.com/shorts/{yt_id}"
            if item["kind"] == "portrait"
            else f"https://www.youtube.com/watch?v={yt_id}"
        )

        upload_entry = {
            "youtube_video_id": yt_id,
            "url": url,
            "title": item["title"],
            "privacy_status": args.privacy,
            "file": str(item["file"]),
            "thumbnail_uploaded": thumb_ok,
            "uploaded_at": now(),
        }
        if item.get("publish_at"):
            upload_entry["publish_at"] = item["publish_at"]
            upload_entry["publish_at_local"] = item["publish_at_local"]
        if key.startswith("portrait_short_"):
            upload_entry["file_sha256"] = file_sha256(item["file"])
        record["uploads"][key] = upload_entry
        record["pending_keys"] = [
            pending["key"]
            for pending in items[index:]
            if args.force or not (record["uploads"].get(pending["key"]) or {}).get("youtube_video_id")
        ]
        record["status"] = "in_progress" if record["pending_keys"] else "completed"
        record.pop("last_error", None)
        record["updated_at"] = now()
        save_json(record, upload_record_path)
        print(f"  Uploaded: {url}")

    record["pending_keys"] = []
    record["status"] = "completed"
    record.pop("last_error", None)
    record["updated_at"] = now()
    save_json(record, upload_record_path)
    print(f"\nYouTube upload report: {upload_record_path}")


if __name__ == "__main__":
    main()
