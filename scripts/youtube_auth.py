#!/usr/bin/env python3
import argparse
import json
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_FILE = ROOT / "config" / "settings.json"
CLIENT_SECRET = ROOT / "secrets" / "youtube-client-secret.json"
TOKEN_FILE = ROOT / "secrets" / "youtube-token.json"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]


def save_credentials(credentials: Credentials, token_file: Path = TOKEN_FILE) -> None:
    """Persist OAuth credentials with owner-only permissions."""
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(credentials.to_json() + "\n", encoding="utf-8")
    token_file.chmod(0o600)


def load_credentials(token_file: Path = TOKEN_FILE) -> Credentials:
    """Load and refresh saved YouTube OAuth credentials."""
    if not token_file.is_file():
        raise SystemExit(
            f"YouTube token not found: {token_file}\n"
            "Run: ./venv/bin/python scripts/youtube_auth.py"
        )

    credentials = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    if not credentials.valid:
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
            save_credentials(credentials, token_file)
        else:
            raise SystemExit(
                "YouTube token is invalid or expired without a refresh token.\n"
                "Re-run: ./venv/bin/python scripts/youtube_auth.py --reset"
            )
    return credentials


def _channel_matches_text(channel: dict, expected_channel: str) -> bool:
    """Check whether a channel's title or custom handle matches expected_channel."""
    needle = expected_channel.strip().lower()
    if not needle:
        return True
    haystack = f"{channel.get('title', '')} {channel.get('custom_url', '')}".lower()
    compact_needle = "".join(needle.split())
    compact_haystack = "".join(haystack.split())
    return needle in haystack or compact_needle in compact_haystack


def list_authorized_channels(youtube) -> list[dict]:
    """Fetch all YouTube channels returned for the current OAuth token."""
    response = youtube.channels().list(
        part="snippet,statistics",
        mine=True,
        maxResults=50,
    ).execute()
    items = response.get("items", [])
    if not items:
        raise SystemExit(
            "No YouTube channel is associated with the authorized Google identity.\n"
            "Re-run scripts/youtube_auth.py --reset and choose the Google/Brand Account that owns your channel."
        )

    channels = []
    for item in items:
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        channels.append({
            "id": item["id"],
            "title": snippet.get("title", ""),
            "custom_url": snippet.get("customUrl", ""),
            "video_count": stats.get("videoCount"),
            "subscriber_count": stats.get("subscriberCount"),
        })
    return channels


def get_authorized_channel(
    youtube,
    expected_channel_id: str | None = None,
    expected_channel: str | None = None,
) -> dict:
    """Fetch the YouTube channel bound to the current OAuth token."""
    channels = list_authorized_channels(youtube)
    if len(channels) > 1:
        print(f"Found {len(channels)} channels on this token:")
        for idx, ch in enumerate(channels, 1):
            handle = f" ({ch['custom_url']})" if ch.get("custom_url") else ""
            print(f"  {idx}. {ch['title']}{handle} [ID: {ch['id']}]")

        if expected_channel_id:
            for ch in channels:
                if ch["id"] == expected_channel_id:
                    return ch
        if expected_channel:
            for ch in channels:
                if _channel_matches_text(ch, expected_channel):
                    return ch

    return channels[0]


def verify_expected_channel(
    channel: dict,
    expected_channel_id: str | None = None,
    expected_channel: str | None = None,
) -> None:
    """Ensure the authorized channel matches the expected ID or name if provided."""
    if expected_channel_id and channel["id"] != expected_channel_id:
        raise SystemExit(
            f"Authorized channel mismatch!\n"
            f"  Expected ID:   {expected_channel_id}\n"
            f"  Authorized ID: {channel['id']} ({channel['title']})\n"
            "Verify youtube.expected_channel_id in config/settings.json, or re-run\n"
            "scripts/youtube_auth.py --reset and select your target channel on Google's picker."
        )

    if expected_channel and not _channel_matches_text(channel, expected_channel):
        handle = f" ({channel['custom_url']})" if channel.get("custom_url") else ""
        raise SystemExit(
            f"Authorized channel mismatch!\n"
            f"  Expected name/handle matching: {expected_channel}\n"
            f"  Authorized channel:            {channel['title']}{handle} [ID: {channel['id']}]\n"
            "Verify youtube.expected_channel in config/settings.json, or re-run\n"
            "scripts/youtube_auth.py --reset and select your target channel on Google's picker."
        )


def print_channel_info(channel: dict) -> None:
    handle = f" ({channel['custom_url']})" if channel.get("custom_url") else ""
    print(f"Authorized YouTube channel: {channel['title']}{handle}")
    print(f"Channel ID: {channel['id']}")


def load_youtube_defaults() -> tuple[str | None, str | None]:
    if not SETTINGS_FILE.is_file():
        return None, None
    try:
        youtube_cfg = json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("youtube", {})
    except (json.JSONDecodeError, OSError):
        return None, None
    return (
        youtube_cfg.get("expected_channel_id") or None,
        youtube_cfg.get("expected_channel") or None,
    )


def save_channel_id_to_settings(channel_id: str) -> None:
    """Persist expected_channel_id into config/settings.json."""
    if not SETTINGS_FILE.is_file():
        return
    settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    settings.setdefault("youtube", {})["expected_channel_id"] = channel_id
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


def parse_args() -> argparse.Namespace:
    default_channel_id, default_channel = load_youtube_defaults()
    parser = argparse.ArgumentParser(
        description="Authorize YouTube Data API access and verify the selected channel."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check the currently saved token and print the authorized channel without re-authenticating.",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Remove any previously saved YouTube token before authenticating.",
    )
    parser.add_argument(
        "--save-channel-id",
        action="store_true",
        help="Save the authorized channel ID to youtube.expected_channel_id in config/settings.json.",
    )
    parser.add_argument(
        "--expected-channel-id",
        default=default_channel_id,
        help="Require the authorized channel to have this exact UC... channel ID.",
    )
    parser.add_argument(
        "--expected-channel",
        default=default_channel,
        help="Require the authorized channel title or handle to match this text.",
    )
    parser.add_argument(
        "--allow-any-channel",
        action="store_true",
        help="Ignore expected_channel / expected_channel_id configured in settings.json.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local OAuth callback port (default: 0 for random free port).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not auto-open a browser; print the authorization URL instead.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    expected_channel_id = None if args.allow_any_channel else args.expected_channel_id
    expected_channel = None if args.allow_any_channel else args.expected_channel

    if args.check:
        print(f"Checking saved token: {TOKEN_FILE}")
        credentials = load_credentials()
        youtube = build("youtube", "v3", credentials=credentials)
        channel = get_authorized_channel(youtube, expected_channel_id, expected_channel)
        print_channel_info(channel)
        verify_expected_channel(channel, expected_channel_id, expected_channel)
        if args.save_channel_id:
            save_channel_id_to_settings(channel["id"])
            print(f"Saved expected_channel_id={channel['id']} to {SETTINGS_FILE}")
        return

    if not CLIENT_SECRET.is_file():
        raise SystemExit(f"OAuth client file not found: {CLIENT_SECRET}")

    client_data = json.loads(CLIENT_SECRET.read_text(encoding="utf-8"))
    if "installed" not in client_data:
        raise SystemExit("Expected a Desktop app OAuth client JSON.")

    if args.reset and TOKEN_FILE.exists():
        TOKEN_FILE.unlink()
        print(f"Removed previous token: {TOKEN_FILE}")
    elif TOKEN_FILE.exists():
        print(f"Existing token found at {TOKEN_FILE}; it will be replaced after verification.")

    target_label = expected_channel or expected_channel_id or "your target YouTube channel"
    print(
        f"Opening Google OAuth consent flow for: {target_label}\n"
        "IMPORTANT: When Google asks you to choose an account/channel, select the\n"
        "Google account / Brand Account channel that owns your target channel.\n",
        flush=True,
    )

    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    credentials = flow.run_local_server(
        host="localhost",
        port=args.port,
        access_type="offline",
        prompt="select_account consent",
        open_browser=not args.no_browser,
    )

    youtube = build("youtube", "v3", credentials=credentials)
    channel = get_authorized_channel(youtube, expected_channel_id, expected_channel)
    print_channel_info(channel)
    try:
        verify_expected_channel(channel, expected_channel_id, expected_channel)
    except SystemExit:
        if TOKEN_FILE.exists():
            print(f"\nNote: Existing token at {TOKEN_FILE} was NOT replaced.", flush=True)
        raise

    save_credentials(credentials)
    print(f"YouTube authorization saved: {TOKEN_FILE}")

    if args.save_channel_id:
        save_channel_id_to_settings(channel["id"])
        print(f"Saved expected_channel_id={channel['id']} to {SETTINGS_FILE}")
    elif not expected_channel_id:
        print(
            f"Tip: To lock uploads strictly to this channel ID, set "
            f"youtube.expected_channel_id to \"{channel['id']}\" in {SETTINGS_FILE} "
            f"(or re-run with --save-channel-id)."
        )

    print(
        "Tip: If Google still returns another account's channel:\n"
        "  1) Re-run with --reset --no-browser and open the printed URL in an Incognito/Private window.\n"
        f"  2) Check YouTube Studio -> Settings -> Permissions on '{target_label}':\n"
        "     if YouTube Studio Channel Permissions is enabled (instead of Brand Account permissions),\n"
        "     OAuth tokens bind to the personal Google account unless Studio Permissions is turned off\n"
        "     (Manage in Brand Account) or you sign in with the channel's Primary Owner login."
    )


if __name__ == "__main__":
    main()
