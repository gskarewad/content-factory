#!/usr/bin/env python3
"""Private Telegram interface for a persistent GitHub Copilot CLI session."""

from __future__ import annotations

import json
import hashlib
import logging
import mimetypes
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from telegram_pipeline_jobs import PipelineError, PipelineJobs, FLOW_NAMES


LOG = logging.getLogger("copilot-telegram")
FILE_MARKER = re.compile(r"^TELEGRAM_FILE:\s*(.+?)\s*$", re.MULTILINE)
MEDIA_SUFFIXES = {
    ".gif",
    ".jpeg",
    ".jpg",
    ".m4a",
    ".mkv",
    ".mov",
    ".mp3",
    ".mp4",
    ".ogg",
    ".pdf",
    ".png",
    ".wav",
    ".webm",
    ".webp",
}
MAX_TELEGRAM_FILE_BYTES = 50 * 1024 * 1024
IMAGE_PREVIEW_BYTES = 10 * 1024 * 1024
VIDEO_PREVIEW_BYTES = 20 * 1024 * 1024
REMOTE_SESSION_LIMIT = 100


class ConfigurationError(RuntimeError):
    """Raised when required bot configuration is absent or invalid."""


class TelegramError(RuntimeError):
    """Raised for Telegram API errors without exposing the bot token."""


class CopilotSessionError(RuntimeError):
    """Raised when Copilot session discovery or preview fails."""


def required_path_env(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default)).expanduser().resolve()


def parse_allowed_roots(value: str, repository: Path) -> tuple[Path, ...]:
    paths = [repository]
    if value:
        paths.extend(Path(item.strip()).expanduser().resolve() for item in value.split(",") if item.strip())
    roots: list[Path] = []
    for path in paths:
        if path not in roots:
            roots.append(path)
    return tuple(roots)


def is_path_allowed(path: Path, roots: tuple[Path, ...]) -> bool:
    resolved = path.resolve()
    return any(resolved == root or root in resolved.parents for root in roots)


def resolve_send_path(raw_path: str, roots: tuple[Path, ...]) -> Path:
    raw_path = raw_path.strip().strip("`").strip('"').strip("'")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        for root in roots:
            candidate = (root / path).resolve()
            if candidate.exists() and is_path_allowed(candidate, roots):
                return candidate
        path = (roots[0] / path).resolve()
    else:
        path = path.resolve()

    if not is_path_allowed(path, roots):
        raise ValueError("That path is outside the configured media directories.")
    if not path.exists():
        raise ValueError("That file does not exist.")
    if not path.is_file():
        raise ValueError("That path is not a file.")
    if path.stat().st_size > MAX_TELEGRAM_FILE_BYTES:
        raise ValueError("Telegram bot uploads are limited to 50 MiB.")
    return path


def recent_media_files(roots: tuple[Path, ...], limit: int = 10) -> list[Path]:
    files = [
        path
        for root in roots
        if root.exists()
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix.lower() in MEDIA_SUFFIXES
        and path.stat().st_size <= MAX_TELEGRAM_FILE_BYTES
    ]
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return files[:limit]


def session_timestamp(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


class State:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {"offset": 0, "chats": {}}
        if path.exists():
            self.data.update(json.loads(path.read_text(encoding="utf-8")))

    @property
    def offset(self) -> int:
        return int(self.data.get("offset", 0))

    @offset.setter
    def offset(self, value: int) -> None:
        self.data["offset"] = value

    def session_id(self, chat_id: int) -> str:
        chats = self.data.setdefault("chats", {})
        key = str(chat_id)
        chat = chats.setdefault(key, {})
        if "sessions" not in chat:
            legacy_id = chat.get("session_id")
            session_id = legacy_id or str(uuid.uuid4())
            chat["sessions"] = [{"id": session_id, "created_at": time.time(), "name": "Chat 1"}]
            chat["active_session_id"] = session_id
        if not chat.get("active_session_id"):
            chat["active_session_id"] = chat["sessions"][-1]["id"]
        if chat != chats.get(key):
            self.save()
        self.save()
        return str(chat["active_session_id"])

    def new_session(self, chat_id: int) -> str:
        session_id = str(uuid.uuid4())
        chat = self.data.setdefault("chats", {}).setdefault(str(chat_id), {})
        sessions = chat.setdefault("sessions", [])
        sessions.append(
            {
                "id": session_id,
                "created_at": time.time(),
                "name": f"Chat {len(sessions) + 1}",
            }
        )
        chat["active_session_id"] = session_id
        self.save()
        return session_id

    def sessions(self, chat_id: int) -> list[dict[str, Any]]:
        self.session_id(chat_id)
        return list(self.data["chats"][str(chat_id)]["sessions"])

    def session(self, chat_id: int, session_id: str) -> dict[str, Any] | None:
        return next(
            (item for item in self.sessions(chat_id) if item.get("id") == session_id),
            None,
        )

    def select_session(self, chat_id: int, session_id: str) -> bool:
        chat = self.data["chats"][str(chat_id)]
        if not any(item["id"] == session_id for item in chat["sessions"]):
            return False
        chat["active_session_id"] = session_id
        self.save()
        return True

    def append_history(self, chat_id: int, role: str, text: str) -> None:
        self.session_id(chat_id)
        chat = self.data["chats"][str(chat_id)]
        active_id = chat["active_session_id"]
        session = next(item for item in chat["sessions"] if item["id"] == active_id)
        history = session.setdefault("history", [])
        cleaned = " ".join(text.strip().split())
        if cleaned:
            history.append({"role": role, "text": cleaned[:4000], "at": time.time()})
            session["history"] = history[-20:]
            self.save()

    def update_session(self, chat_id: int, session_id: str, **values: Any) -> bool:
        for session in self.sessions(chat_id):
            if session["id"] == session_id:
                session.update(values)
                self.save()
                return True
        return False

    def visible_sessions(self, chat_id: int) -> list[dict[str, Any]]:
        sessions = [item for item in self.sessions(chat_id) if not item.get("archived")]
        return sorted(
            sessions,
            key=lambda item: (
                not bool(item.get("pinned")),
                -session_timestamp(item.get("modified_at") or item.get("created_at")),
            ),
        )

    def set_template(self, chat_id: int, flow: str, values: dict[str, Any]) -> None:
        chat = self.data.setdefault("chats", {}).setdefault(str(chat_id), {})
        templates = chat.setdefault("templates", {})
        templates[flow] = {**templates.get(flow, {}), **values}
        self.save()

    def template(self, chat_id: int, flow: str) -> dict[str, Any]:
        self.session_id(chat_id)
        return dict(
            self.data["chats"][str(chat_id)].get("templates", {}).get(
                flow,
                {
                    "online": {"title": ""},
                    "offline": {"formats": ["landscape", "portrait"]},
                    "character": {"target_minutes": 30, "hero_clips": 4},
                }[flow],
            )
        )

    def history(self, chat_id: int, session_id: str | None = None) -> list[dict[str, Any]]:
        sessions = self.sessions(chat_id)
        target_id = session_id or self.session_id(chat_id)
        session = next((item for item in sessions if item["id"] == target_id), None)
        return list(session.get("history", [])) if session else []

    def set_pending_action(self, chat_id: int, action: str) -> None:
        chat = self.data.setdefault("chats", {}).setdefault(str(chat_id), {})
        chat["pending_action"] = action
        self.save()

    def pop_pending_action(self, chat_id: int) -> str:
        chat = self.data.setdefault("chats", {}).setdefault(str(chat_id), {})
        action = str(chat.pop("pending_action", ""))
        if action:
            self.save()
        return action

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(self.path.suffix + ".tmp")
            temporary.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            temporary.replace(self.path)
            self.path.chmod(0o600)


class Telegram:
    def __init__(self, token: str):
        self.token = token
        self.api_url = f"https://api.telegram.org/bot{token}/"
        self.file_url = f"https://api.telegram.org/file/bot{token}/"

    def request(
        self,
        method: str,
        fields: dict[str, Any] | None = None,
        upload: Path | None = None,
        upload_field: str = "document",
        timeout: int = 70,
    ) -> dict[str, Any]:
        fields = fields or {}
        if upload is None:
            body = json.dumps(fields).encode("utf-8")
            headers = {"Content-Type": "application/json"}
        else:
            body, content_type = self._multipart_body(fields, upload, upload_field)
            headers = {"Content-Type": content_type}

        request = Request(self.api_url + method, data=body, headers=headers, method="POST")
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise TelegramError(f"Telegram API rejected {method}: {detail[:500]}") from None
        except URLError as exc:
            raise TelegramError(f"Telegram API connection failed for {method}: {exc.reason}") from None

        if not payload.get("ok"):
            raise TelegramError(f"Telegram API failed for {method}: {payload.get('description', 'unknown error')}")
        return payload["result"]

    @staticmethod
    def _multipart_body(
        fields: dict[str, Any], upload: Path, upload_field: str
    ) -> tuple[bytes, str]:
        boundary = f"copilot-telegram-{uuid.uuid4().hex}"
        chunks: list[bytes] = []
        for name, value in fields.items():
            chunks.extend(
                (
                    f"--{boundary}\r\n".encode(),
                    f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                    str(value).encode(),
                    b"\r\n",
                )
            )
        mime_type = mimetypes.guess_type(upload.name)[0] or "application/octet-stream"
        chunks.extend(
            (
                f"--{boundary}\r\n".encode(),
                (
                    f'Content-Disposition: form-data; name="{upload_field}"; '
                    f'filename="{quote(upload.name)}"\r\n'
                ).encode(),
                f"Content-Type: {mime_type}\r\n\r\n".encode(),
                upload.read_bytes(),
                b"\r\n",
                f"--{boundary}--\r\n".encode(),
            )
        )
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    def download(self, file_id: str, destination: Path) -> Path:
        metadata = self.request("getFile", {"file_id": file_id})
        remote_path = str(metadata["file_path"])
        request = Request(self.file_url + quote(remote_path, safe="/"))
        try:
            with urlopen(request, timeout=120) as response:
                length = int(response.headers.get("Content-Length", "0"))
                if length > MAX_TELEGRAM_FILE_BYTES:
                    raise TelegramError("The incoming Telegram file exceeds 50 MiB.")
                with destination.open("wb") as output:
                    shutil.copyfileobj(response, output, length=1024 * 256)
        except HTTPError as exc:
            raise TelegramError(f"Telegram file download failed with HTTP {exc.code}.") from None
        except URLError as exc:
            raise TelegramError(f"Telegram file download failed: {exc.reason}") from None
        if destination.stat().st_size > MAX_TELEGRAM_FILE_BYTES:
            destination.unlink(missing_ok=True)
            raise TelegramError("The incoming Telegram file exceeds 50 MiB.")
        return destination

    def send_text(self, chat_id: int, text: str) -> None:
        text = text.strip() or "No text was returned."
        for start in range(0, len(text), 3900):
            self.request(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": text[start : start + 3900],
                    "disable_web_page_preview": True,
                    "reply_markup": self.persistent_keyboard(),
                },
            )

    @staticmethod
    def persistent_keyboard() -> dict[str, Any]:
        return {
            "keyboard": [
                [{"text": "Chats"}, {"text": "Files"}, {"text": "Progress"}],
                [{"text": "New Chat"}, {"text": "Run Pipeline"}, {"text": "Help"}],
            ],
            "resize_keyboard": True,
            "is_persistent": True,
        }

    def send_file(self, chat_id: int, path: Path) -> None:
        self.request("sendDocument", {"chat_id": chat_id}, upload=path)

    def send_voice(self, chat_id: int, path: Path) -> None:
        self.request(
            "sendVoice",
            {"chat_id": chat_id},
            upload=path,
            upload_field="voice",
        )

    def send_media_preview(self, chat_id: int, path: Path) -> bool:
        suffix = path.suffix.lower()
        try:
            if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
                if path.stat().st_size <= IMAGE_PREVIEW_BYTES:
                    self.request(
                        "sendPhoto",
                        {"chat_id": chat_id, "caption": path.name[:1024]},
                        upload=path,
                        upload_field="photo",
                    )
                    return True
            if suffix in {".mp4", ".mov", ".webm"} and path.stat().st_size <= VIDEO_PREVIEW_BYTES:
                self.request(
                    "sendVideo",
                    {"chat_id": chat_id, "caption": path.name[:1024]},
                    upload=path,
                    upload_field="video",
                )
                return True
        except TelegramError:
            LOG.warning("Preview failed for %s; file download remains available.", path)
        return False

    def edit_text(self, chat_id: int, message_id: int, text: str, keyboard: Any = None) -> None:
        fields: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:3900],
            "disable_web_page_preview": True,
        }
        if keyboard:
            fields["reply_markup"] = keyboard
        try:
            self.request("editMessageText", fields)
        except TelegramError:
            LOG.warning("Could not edit Telegram message %s.", message_id)

    def send_file_menu(
        self,
        chat_id: int,
        files: list[Path],
        title: str = "Newest generated files — tap a file for a preview/download:",
        navigation: dict[str, str] | None = None,
    ) -> None:
        if not files:
            self.send_text(chat_id, "No generated media files were found in the approved directories.")
            return
        keyboard = []
        for path in files:
            token = hashlib.sha256(str(path).encode()).hexdigest()[:24]
            created = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
            label = (
                f"{path.name} · {created:%Y-%m-%d %H:%M %z} · "
                f"{path.stat().st_size / 1024 / 1024:.1f} MiB"
            )
            keyboard.append(
                [
                    {"text": label[:64], "callback_data": f"preview:{token}"},
                    {"text": "⬇", "callback_data": f"file:{token}"},
                ]
            )
        if navigation:
            keyboard.append(
                [
                    {"text": label, "callback_data": callback}
                    for label, callback in navigation.items()
                ]
            )
        self.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": title,
                "reply_markup": {"inline_keyboard": keyboard},
                "disable_web_page_preview": True,
            },
        )

    def send_main_menu(self, chat_id: int, message: str = "Choose an action:") -> None:
        self.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": message,
                "reply_markup": {
                    "keyboard": self.persistent_keyboard()["keyboard"],
                    "resize_keyboard": True,
                    "is_persistent": True,
                },
            },
        )

    def send_session_menu(self, chat_id: int, sessions: list[dict[str, Any]], active_id: str) -> None:
        keyboard = []
        for session in sessions[:10]:
            created_value = session.get("modified_at") or session.get("created_at", 0)
            if isinstance(created_value, str):
                try:
                    created = datetime.fromisoformat(created_value.replace("Z", "+00:00")).astimezone()
                except ValueError:
                    created = datetime.now().astimezone()
            else:
                created = datetime.fromtimestamp(float(created_value)).astimezone()
            marker = "✓ " if session["id"] == active_id else ""
            preview = ""
            for item in reversed(session.get("history", [])):
                if item.get("role") == "you":
                    preview = " · " + str(item.get("text", ""))
                    break
            if session.get("source") == "remote":
                preview = preview or " · cloud"
            label = (
                f"{marker}{session.get('name', 'Chat')} · {created:%Y-%m-%d %H:%M}{preview}"
            )
            keyboard.append(
                [
                    {"text": label[:64], "callback_data": f"session:{session['id']}"},
                    {"text": "⚙", "callback_data": f"session_menu:{session['id']}"},
                ]
            )
        keyboard.append([{"text": "✨ Start new chat", "callback_data": "new_session"}])
        self.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": "Choose a Copilot chat session. Switching preserves each session's history.",
                "reply_markup": {"inline_keyboard": keyboard},
            },
        )

    def send_pipeline_menu(self, chat_id: int, templates: bool = False) -> None:
        prefix = "template:" if templates else "flow:"
        title = "Choose a flow template to edit:" if templates else "Choose the pipeline flow:"
        self.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": title,
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": "Online — Gemini TTS/images", "callback_data": prefix + "online"}],
                        [{"text": "Offline — local TTS/images", "callback_data": prefix + "offline"}],
                        [{"text": "Character story flow", "callback_data": prefix + "character"}],
                        [{"text": "⚙ Edit templates", "callback_data": "templates"}],
                    ]
                },
            },
        )

    def send_pipeline_runs(
        self, chat_id: int, runs: list[dict[str, Any]], pipeline_jobs: PipelineJobs
    ) -> None:
        if not runs:
            self.send_main_menu(chat_id, "No Telegram pipeline runs have been started yet.")
            return
        keyboard = []
        for run in runs:
            created = datetime.fromtimestamp(float(run["started_at"])).astimezone()
            status = pipeline_jobs.details(run)["status"].replace("_", " ")
            keyboard.append(
                [{
                    "text": f"{status.title()} · {FLOW_NAMES[run['flow']]} · {created:%Y-%m-%d %H:%M}",
                    "callback_data": f"progress:{run['id']}",
                }]
            )
        self.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": "Tap a pipeline run to view progress, approvals, outputs, or cancellation:",
                "reply_markup": {"inline_keyboard": keyboard},
            },
        )

    def send_pipeline_details(self, chat_id: int, run: dict[str, Any], details: dict[str, Any], text: str) -> None:
        buttons = [[{"text": "🔄 Refresh", "callback_data": f"progress:{run['id']}"}]]
        if details["status"] in {"running", "launching"}:
            buttons.append([{"text": "🛑 Cancel pipeline", "callback_data": f"cancel:{run['id']}"}])
        if details["status"] in {"failed", "cancelled", "pending_quota"}:
            buttons.append([{"text": "🔁 Retry/resume", "callback_data": f"retry:{run['id']}"}])
        if details["awaiting_approval"]:
            gate = details["awaiting_approval"]
            buttons.append(
                [
                    {"text": f"👀 Review {gate}", "callback_data": f"review:{run['id']}:{gate}"},
                    {"text": "✅ Approve", "callback_data": f"approve:{run['id']}:{gate}"},
                ]
            )
        outputs = [
            Path(path)
            for path in details["outputs"].values()
            if isinstance(path, str) and Path(path).is_file()
        ]
        for path in outputs:
            if path.stat().st_size <= MAX_TELEGRAM_FILE_BYTES:
                token = hashlib.sha256(str(path).encode()).hexdigest()[:24]
                buttons.append(
                    [
                        {"text": f"👁 {path.name}"[:64], "callback_data": f"preview:{token}"},
                        {"text": "⬇ Download", "callback_data": f"file:{token}"},
                    ]
                )
        keyboard = {"inline_keyboard": buttons[:10]}
        message_id = run.get("progress_message_id")
        if message_id:
            self.edit_text(chat_id, int(message_id), text, keyboard)
            return
        result = self.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text,
                "reply_markup": keyboard,
                "disable_web_page_preview": True,
            },
        )
        run["progress_message_id"] = result.get("message_id")

    def answer_callback(self, callback_id: str, text: str) -> None:
        self.request("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def typing(self, chat_id: int) -> None:
        try:
            self.request("sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=15)
        except TelegramError:
            LOG.warning("Could not send Telegram typing status.")


class CopilotTelegramBot:
    def __init__(self) -> None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        allowed_value = os.environ.get("TELEGRAM_ALLOWED_USER_IDS", "").strip()
        self.bootstrap_ids = os.environ.get("TELEGRAM_BOOTSTRAP_ID_DISCOVERY", "").lower() in {
            "1",
            "true",
            "yes",
        }
        if not token:
            raise ConfigurationError("TELEGRAM_BOT_TOKEN is not configured.")
        if not allowed_value and not self.bootstrap_ids:
            raise ConfigurationError(
                "TELEGRAM_ALLOWED_USER_IDS is not configured; set it or enable "
                "TELEGRAM_BOOTSTRAP_ID_DISCOVERY temporarily."
            )
        try:
            self.allowed_users = {
                int(value.strip()) for value in allowed_value.split(",") if value.strip()
            }
        except ValueError as exc:
            raise ConfigurationError("TELEGRAM_ALLOWED_USER_IDS must contain numeric IDs.") from exc

        self.repository = required_path_env("COPILOT_REPOSITORY", str(Path.home() / "content-factory"))
        if not self.repository.is_dir():
            raise ConfigurationError(f"COPILOT_REPOSITORY is not a directory: {self.repository}")
        self.roots = parse_allowed_roots(os.environ.get("COPILOT_TELEGRAM_MEDIA_ROOTS", ""), self.repository)
        state_path = required_path_env(
            "COPILOT_TELEGRAM_STATE", str(Path.home() / ".local/state/copilot-telegram/state.json")
        )
        self.incoming = required_path_env(
            "COPILOT_TELEGRAM_INCOMING", str(Path.home() / ".local/share/copilot-telegram/incoming")
        )
        self.incoming.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.telegram = Telegram(token)
        self.state = State(state_path)
        self.copilot = os.environ.get("COPILOT_BIN", shutil.which("copilot") or "")
        if not self.copilot:
            fallback = Path.home() / ".local/bin/copilot"
            self.copilot = str(fallback) if fallback.exists() else ""
        if not self.copilot:
            raise ConfigurationError("GitHub Copilot CLI was not found.")
        self.timeout = int(os.environ.get("COPILOT_TELEGRAM_TIMEOUT_SECONDS", "1800"))
        self.session_timeout = int(
            os.environ.get("COPILOT_TELEGRAM_SESSION_TIMEOUT_SECONDS", "120")
        )
        pipeline_state = required_path_env(
            "COPILOT_TELEGRAM_PIPELINE_STATE",
            str(Path.home() / ".local/state/copilot-telegram/pipelines.json"),
        )
        self.pipeline_jobs = PipelineJobs(self.repository, pipeline_state)
        self.pipeline_inputs: dict[int, dict[str, str]] = {}
        self.copilot_processes: dict[int, subprocess.Popen[str]] = {}
        self.pending_text: dict[int, str] = {}
        self.voice_texts: dict[str, str] = {}

    def _copilot_base_command(self, session: dict[str, Any], prompt: str) -> list[str]:
        command = [
            self.copilot,
            "-C",
            str(self.repository),
        ]
        if session.get("source") == "remote":
            command.append(f"--resume={session['resume_id']}")
        else:
            command.extend(["--session-id", str(session["id"])])
        command.extend(
            [
                "--autopilot",
                "--allow-all",
                "--trust-folder",
                "--silent",
                "--no-color",
                "--stream",
                "off",
                "--prompt",
                prompt,
            ]
        )
        return command

    def _run_session_command(
        self, command: list[str], timeout: int, *, error_prefix: str
    ) -> str:
        environment = os.environ.copy()
        environment.pop("TELEGRAM_BOT_TOKEN", None)
        try:
            result = subprocess.run(
                command,
                cwd=self.repository,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CopilotSessionError(f"{error_prefix} timed out.") from exc
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip() or f"exit status {result.returncode}"
            raise CopilotSessionError(f"{error_prefix} failed: {detail[-2000:]}")
        return result.stdout.strip()

    def _remote_sessions(self) -> list[dict[str, Any]]:
        command = [
            self.copilot,
            "sessions",
            "list",
            "--remote",
            "--json",
            "--limit",
            str(REMOTE_SESSION_LIMIT),
        ]
        raw = self._run_session_command(
            command, self.session_timeout, error_prefix="Cloud session listing"
        )
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CopilotSessionError("Cloud session listing returned invalid JSON.") from exc
        sessions = payload.get("sessions")
        if not isinstance(sessions, list):
            raise CopilotSessionError("Cloud session listing returned no session list.")
        result = []
        for item in sessions:
            if not isinstance(item, dict) or not item.get("taskId"):
                continue
            result.append(
                {
                    "id": f"remote:{item['taskId']}",
                    "source": "remote",
                    "resume_id": str(item["taskId"]),
                    "name": str(item.get("name") or "Cloud session"),
                    "created_at": item.get("createdAt", ""),
                    "modified_at": item.get("modifiedAt", ""),
                    "repository": item.get("repository") or "",
                    "branch": item.get("branch") or "",
                }
            )
        return result

    def _sync_remote_sessions(self, chat_id: int) -> list[dict[str, Any]]:
        local = [
            item for item in self.state.sessions(chat_id) if item.get("source") != "remote"
        ]
        remote = self._remote_sessions()
        active_id = self.state.session_id(chat_id)
        for item in remote:
            existing = self.state.session(chat_id, item["id"])
            if existing:
                updates = {
                    key: value
                    for key, value in item.items()
                    if value and (key != "name" or not existing.get("custom_name"))
                }
                existing.update(updates)
            else:
                self.state.data["chats"][str(chat_id)]["sessions"].append(item)
        visible = local + remote
        if not self.state.session(chat_id, active_id):
            self.state.data["chats"][str(chat_id)]["active_session_id"] = (
                local[0]["id"] if local else (remote[0]["id"] if remote else active_id)
            )
        self.state.save()
        return visible

    def _session_summary(self, session: dict[str, Any]) -> str:
        prompt = (
            "Read-only transcript preview. Do not use tools, edit files, or start jobs. "
            "Return only the last two user/assistant message pairs from this resumed "
            "conversation, preserving the original wording as closely as possible. "
            "If fewer exist, return only those available. Use exactly one line per message "
            "with the prefixes 'User:' or 'Copilot:'."
        )
        return self._run_session_command(
            self._copilot_base_command(session, prompt),
            self.session_timeout,
            error_prefix="Conversation preview",
        )

    def run(self) -> None:
        LOG.info("Telegram bot started for %d allowed user(s).", len(self.allowed_users))
        while True:
            try:
                updates = self.telegram.request(
                    "getUpdates",
                    {
                        "offset": self.state.offset,
                        "timeout": 45,
                        "allowed_updates": ["message", "callback_query"],
                    },
                    timeout=60,
                )
                for update in updates:
                    self._process_update(update)
                    self.state.offset = int(update["update_id"]) + 1
                    self.state.save()
                self._send_pipeline_notifications()
            except TelegramError:
                LOG.exception("Telegram polling error; retrying.")
                time.sleep(5)

    def _process_update(self, update: dict[str, Any]) -> None:
        callback = update.get("callback_query")
        if callback:
            try:
                self._process_file_callback(callback)
            except Exception:
                LOG.exception("Failed to process callback update %s.", update.get("update_id"))
                try:
                    chat_id = int(
                        ((callback.get("message") or {}).get("chat") or {}).get("id", 0)
                    )
                    if chat_id:
                        self.telegram.send_text(
                            chat_id, "That button action failed on the VM. Please try again."
                        )
                except TelegramError:
                    LOG.exception("Could not report the callback failure to Telegram.")
            return
        message = update.get("message") or {}
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        user_id = int(sender.get("id", 0))
        chat_id = int(chat.get("id", 0))
        if self.bootstrap_ids and user_id not in self.allowed_users and chat.get("type") == "private":
            text = str(message.get("text") or "").strip().lower().split("@", 1)[0]
            if text == "/id":
                self.telegram.send_text(
                    chat_id,
                    f"Your numeric Telegram user ID is: {user_id}\n"
                    "Add it to TELEGRAM_ALLOWED_USER_IDS, disable "
                    "TELEGRAM_BOOTSTRAP_ID_DISCOVERY, then restart the service.",
                )
            return
        if user_id not in self.allowed_users or chat.get("type") != "private":
            return
        try:
            self._handle_message(chat_id, message)
        except Exception:
            LOG.exception("Failed to process update %s.", update.get("update_id"))
            try:
                self.telegram.send_text(chat_id, "The request failed on the VM. Check the bot service logs.")
            except TelegramError:
                LOG.exception("Could not report the update failure to Telegram.")

    def _process_file_callback(self, callback: dict[str, Any]) -> None:
        callback_id = str(callback.get("id", ""))
        sender = callback.get("from") or {}
        message = callback.get("message") or {}
        chat_id = int((message.get("chat") or {}).get("id", 0))
        user_id = int(sender.get("id", 0))
        data = str(callback.get("data") or "")
        if user_id not in self.allowed_users:
            if callback_id:
                self.telegram.answer_callback(callback_id, "Not authorized.")
            return

        if data == "sessions":
            self.telegram.answer_callback(callback_id, "Loading sessions…")
            self._show_sessions(chat_id)
            return
        if data == "new_session":
            self.state.new_session(chat_id)
            self.telegram.answer_callback(callback_id, "New chat started.")
            self.telegram.send_main_menu(chat_id, "New Copilot chat started.")
            return
        if data == "templates":
            self.telegram.answer_callback(callback_id, "Choose a flow.")
            self.telegram.send_pipeline_menu(chat_id, templates=True)
            return
        if data == "files":
            self.telegram.answer_callback(callback_id, "Loading files…")
            self.telegram.send_file_menu(chat_id, recent_media_files(self.roots))
            return
        if data == "status":
            self.telegram.answer_callback(callback_id, "Loading status…")
            self._show_status(chat_id)
            return
        if data == "help":
            self.telegram.answer_callback(callback_id, "Showing help…")
            self.telegram.send_main_menu(chat_id, self._help_text())
            return
        if data == "pipeline":
            self.telegram.answer_callback(callback_id, "Choose a flow…")
            self.telegram.send_pipeline_menu(chat_id)
            return
        if data == "pipeline_progress":
            self.telegram.answer_callback(callback_id, "Loading pipelines…")
            self.telegram.send_pipeline_runs(
                chat_id,
                self.pipeline_jobs.discover_repository_jobs(chat_id),
                self.pipeline_jobs,
            )
            return
        if data.startswith("flow:"):
            flow = data.removeprefix("flow:")
            pending = self.pipeline_inputs.setdefault(chat_id, {})
            pending["flow"] = flow
            source = pending.get("source", "")
            if source:
                try:
                    self._launch_pipeline(chat_id, flow, source)
                    self.pipeline_inputs.pop(chat_id, None)
                except PipelineError as exc:
                    self.telegram.answer_callback(callback_id, "Input needed.")
                    self.telegram.send_text(chat_id, str(exc))
            else:
                instruction = (
                    "Send the YouTube URL to use."
                    if flow in {"online", "offline"}
                    else "Send the story premise and character idea to use."
                )
                self.telegram.answer_callback(callback_id, FLOW_NAMES[flow])
                self.telegram.send_text(chat_id, f"{FLOW_NAMES[flow]} selected.\n{instruction}")
            return
        if data.startswith("template:"):
            flow = data.removeprefix("template:")
            self.pending_text[chat_id] = f"template:{flow}"
            self.telegram.answer_callback(callback_id, "Template edit.")
            current = self.state.template(chat_id, flow)
            examples = {
                "online": "title=My translated title",
                "offline": "formats=landscape,portrait",
                "character": "target_minutes=30 hero_clips=4",
            }
            self.telegram.send_text(
                chat_id,
                f"Current {flow} template: {json.dumps(current)}\n"
                f"Send options like: {examples[flow]}",
            )
            return
        if data.startswith("progress:"):
            self._show_pipeline(chat_id, data.removeprefix("progress:"))
            self.telegram.answer_callback(callback_id, "Progress refreshed.")
            return
        if data.startswith("cancel:"):
            try:
                run = self.pipeline_jobs.cancel(data.removeprefix("cancel:"), chat_id)
                self.telegram.answer_callback(callback_id, "Cancellation sent.")
                self._show_pipeline(chat_id, run["id"])
            except PipelineError as exc:
                self.telegram.answer_callback(callback_id, str(exc))
            return
        if data.startswith("retry:"):
            try:
                old_run = self.pipeline_jobs.get(data.removeprefix("retry:"), chat_id)
                resumed = self.pipeline_jobs.launch(
                    chat_id,
                    old_run["flow"],
                    old_run["source"],
                    options=old_run.get("options"),
                )
                self.telegram.answer_callback(callback_id, "Pipeline resumed.")
                self._show_pipeline(chat_id, resumed["id"])
            except PipelineError as exc:
                self.telegram.answer_callback(callback_id, str(exc))
            return
        if data.startswith("approve:"):
            _, run_id, gate = data.split(":", 2)
            try:
                run = self.pipeline_jobs.get(run_id, chat_id)
                resumed = self.pipeline_jobs.resume_approval(run, gate)
                self.telegram.answer_callback(callback_id, f"{gate.title()} approved.")
                self._show_pipeline(chat_id, resumed["id"])
            except (PipelineError, ValueError) as exc:
                self.telegram.answer_callback(callback_id, str(exc))
            return
        if data.startswith("session:"):
            session_id = data.removeprefix("session:")
            session = self.state.session(chat_id, session_id)
            if session and self.state.select_session(chat_id, session_id):
                self.telegram.answer_callback(callback_id, "Chat switched.")
                try:
                    preview = self._history_preview(chat_id, session_id)
                except CopilotSessionError as exc:
                    LOG.warning("Could not load session preview: %s", exc)
                    preview = (
                        "Cloud chat switched, but its preview could not be loaded. "
                        "Your next message will still resume it."
                    )
                self.telegram.send_main_menu(chat_id, preview)
            else:
                self.telegram.answer_callback(callback_id, "That chat no longer exists.")
            return
        if data.startswith("session_menu:"):
            session_id = data.removeprefix("session_menu:")
            self._show_session_controls(chat_id, session_id)
            self.telegram.answer_callback(callback_id, "Session controls.")
            return
        if data.startswith("pin_session:"):
            session_id = data.removeprefix("pin_session:")
            session = next(
                (item for item in self.state.sessions(chat_id) if item["id"] == session_id), None
            )
            if session:
                self.state.update_session(chat_id, session_id, pinned=not session.get("pinned"))
                self.telegram.answer_callback(callback_id, "Pin updated.")
                self._show_sessions(chat_id)
            return
        if data.startswith("archive_session:"):
            session_id = data.removeprefix("archive_session:")
            self.state.update_session(chat_id, session_id, archived=True)
            self.telegram.answer_callback(callback_id, "Chat archived.")
            self._show_sessions(chat_id)
            return
        if data.startswith("rename_session:"):
            session_id = data.removeprefix("rename_session:")
            if not self.state.session(chat_id, session_id):
                self.telegram.answer_callback(callback_id, "That chat no longer exists.")
                return
            self.state.set_pending_action(chat_id, f"rename:{session_id}")
            self.telegram.answer_callback(callback_id, "Send the new chat name.")
            self.telegram.send_text(
                chat_id,
                "Send the new name for this chat, or use /rename <new name>.",
            )
            return
        if data.startswith("preview:"):
            path = self._file_from_token(chat_id, data.removeprefix("preview:"))
            if path and self.telegram.send_media_preview(chat_id, path):
                self.telegram.answer_callback(callback_id, "Preview sent.")
            else:
                self.telegram.answer_callback(callback_id, "No inline preview; download the file.")
                if path:
                    self.telegram.send_file(chat_id, path)
            return
        if data.startswith("review:"):
            _, run_id, gate = data.split(":", 2)
            self._review_pipeline_gate(chat_id, run_id, gate)
            self.telegram.answer_callback(callback_id, "Review sent.")
            return
        if data.startswith("changes:"):
            _, run_id, gate = data.split(":", 2)
            self.pending_text[chat_id] = f"pipeline_changes:{run_id}:{gate}"
            self.telegram.answer_callback(callback_id, "Describe the requested changes.")
            self.telegram.send_text(
                chat_id,
                f"Tell me what should change in the {gate}. I will route it to Copilot.",
            )
            return
        if data.startswith("files_kind:"):
            kind = data.removeprefix("files_kind:")
            self.telegram.answer_callback(callback_id, f"{kind.title()} files.")
            self._send_file_page(chat_id, kind, 0)
            return
        if data.startswith("filepage:"):
            _, kind, offset = data.split(":", 2)
            self._send_file_page(chat_id, kind, int(offset))
            self.telegram.answer_callback(callback_id, "Page loaded.")
            return
        if data == "confirm_pipeline":
            pending = self.pipeline_inputs.pop(chat_id, None) or {}
            if pending.get("flow") and pending.get("source"):
                self.telegram.answer_callback(callback_id, "Starting pipeline.")
                self._launch_pipeline(
                    chat_id, pending["flow"], pending["source"], confirmed=True
                )
            else:
                self.telegram.answer_callback(callback_id, "Pipeline confirmation expired.")
            return
        if data == "cancel_copilot":
            process = self.copilot_processes.pop(chat_id, None)
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                self.telegram.answer_callback(callback_id, "Copilot is stopping.")
                self.telegram.send_text(chat_id, "Stopped the current Copilot request.")
            else:
                self.telegram.answer_callback(callback_id, "No active Copilot request.")
            return
        if data.startswith("speak:"):
            token = data.removeprefix("speak:")
            text = self.voice_texts.get(token)
            if not text:
                self.telegram.answer_callback(callback_id, "That voice reply expired.")
                return
            self.telegram.answer_callback(callback_id, "Generating voice reply…")
            self._start_voice_reply(chat_id, text)
            return
        if data.startswith("file:"):
            token = data.removeprefix("file:")
            candidates = recent_media_files(self.roots, limit=100)
            for path in self.pipeline_jobs.output_files(chat_id):
                if path not in candidates:
                    candidates.append(path)
            matches = [
                path for path in candidates
                if hashlib.sha256(str(path).encode()).hexdigest()[:24] == token
            ]
            if not matches:
                self.telegram.answer_callback(
                    callback_id, "That file is no longer in the latest media list."
                )
                return
            self.telegram.answer_callback(callback_id, "Sending file…")
            self.telegram.send_file(chat_id, resolve_send_path(str(matches[0]), self.roots))
            return
        self.telegram.answer_callback(callback_id, "Unknown action.")

    def _handle_message(self, chat_id: int, message: dict[str, Any]) -> None:
        text = str(message.get("text") or message.get("caption") or "").strip()
        command = text.split(maxsplit=1)[0].lower().split("@", 1)[0] if text else ""
        persistent_commands = {
            "Chats": "/sessions",
            "Files": "/files",
            "Progress": "/progress",
            "New Chat": "/new",
            "Run Pipeline": "/pipeline",
            "Help": "/help",
        }
        if text in persistent_commands:
            text = persistent_commands[text]
            command = text
        pending_action = self.pending_text.pop(chat_id, "") or self.state.pop_pending_action(chat_id)
        if pending_action.startswith("rename:"):
            session_id = pending_action.removeprefix("rename:")
            name = " ".join(text.split())[:80]
            if not name:
                self.telegram.send_text(chat_id, "The chat name cannot be empty. Try Rename again.")
                return
            if not self.state.update_session(
                chat_id, session_id, name=name, custom_name=True
            ):
                self.telegram.send_text(chat_id, "That chat no longer exists. Open Chats and try again.")
                return
            self.telegram.send_text(chat_id, f"Chat renamed to: {name}")
            self._show_sessions(chat_id)
            return
        if pending_action.startswith("template:"):
            flow = pending_action.removeprefix("template:")
            self._configure_template(chat_id, f"/template {flow} {text}")
            return
        if pending_action.startswith("pipeline_changes:"):
            _, run_id, gate = pending_action.split(":", 2)
            run = self.pipeline_jobs.get(run_id, chat_id)
            review_path = Path(run.get("manifest") or "")
            prompt = (
                f"Revise the '{gate}' artifacts for pipeline run {run_id}. "
                f"User feedback: {text}\nManifest: {review_path}\n"
                "Regenerate only the affected approval artifacts and preserve the existing "
                "pipeline signatures and resumability."
            )
            self.state.append_history(chat_id, "you", prompt)
            self._start_copilot(chat_id, prompt, [])
            return
        if command in {"/start", "/help"}:
            self.telegram.send_main_menu(chat_id, self._help_text())
            return
        if command == "/new":
            self.state.new_session(chat_id)
            self.telegram.send_main_menu(
                chat_id, "Started a new Copilot conversation. Send a message to begin."
            )
            return
        if command == "/status":
            self._show_status(chat_id)
            return
        if command == "/rename":
            name = text.split(maxsplit=1)[1].strip() if " " in text else ""
            if not name:
                self.telegram.send_text(chat_id, "Usage: /rename <new chat name>")
                return
            session_id = self.state.session_id(chat_id)
            if self.state.update_session(
                chat_id,
                session_id,
                name=" ".join(name.split())[:80],
                custom_name=True,
            ):
                self.telegram.send_text(
                    chat_id, f"Chat renamed to: {' '.join(name.split())[:80]}"
                )
                self._show_sessions(chat_id)
            else:
                self.telegram.send_text(chat_id, "The active chat could not be renamed.")
            return
        if command in {"/sessions", "/chats"}:
            self._show_sessions(chat_id)
            return
        if command == "/cloud-sessions":
            self._show_sessions(chat_id)
            return
        if command == "/files":
            self._send_file_page(chat_id, "all", 0)
            return
        if command == "/find":
            query = text.split(maxsplit=1)[1] if " " in text else ""
            files = filter_media_files(recent_media_files(self.roots, limit=500), query=query)
            self.telegram.send_file_menu(chat_id, files[:30], title=f"Files matching: {query}")
            return
        if command == "/send":
            raw_path = text.split(maxsplit=1)[1] if " " in text else ""
            if not raw_path:
                self.telegram.send_text(chat_id, "Usage: /send <path>")
                return
            self.telegram.send_file(chat_id, resolve_send_path(raw_path, self.roots))
            return
        if command == "/template":
            self._configure_template(chat_id, text)
            return
        if command == "/speak":
            value = text.split(maxsplit=1)[1] if " " in text else ""
            if not value:
                self.telegram.send_text(chat_id, "Usage: /speak <text>")
            else:
                self._start_voice_reply(chat_id, value)
            return
        if command in {"/pipeline", "/pipelines"}:
            self.telegram.send_pipeline_menu(chat_id)
            return
        if command == "/progress":
            runs = self.pipeline_jobs.discover_repository_jobs(chat_id)
            self.telegram.send_pipeline_runs(chat_id, runs, self.pipeline_jobs)
            return
        if command.startswith("/online") or command.startswith("/offline") or command.startswith(
            "/character"
        ):
            flow = command.removeprefix("/")
            source = text.split(maxsplit=1)[1] if " " in text else ""
            try:
                self._launch_pipeline(chat_id, flow, source)
            except PipelineError as exc:
                self.telegram.send_text(chat_id, str(exc))
            return

        pending = self.pipeline_inputs.get(chat_id)
        if pending and pending.get("flow") and not attachments_if_present(message):
            try:
                self._launch_pipeline(chat_id, pending["flow"], text)
                self.pipeline_inputs.pop(chat_id, None)
            except PipelineError as exc:
                self.telegram.send_text(chat_id, str(exc))
            return
        if is_youtube_url(text):
            self.pipeline_inputs[chat_id] = {"source": text}
            self.telegram.send_text(
                chat_id, "YouTube URL received. Choose Online or Offline for this source."
            )
            self.telegram.send_pipeline_menu(chat_id)
            return

        attachments = self._download_attachments(chat_id, message)
        prompt = text or "Please inspect the attached file(s) and tell me what you find."
        if attachments:
            prompt += "\n\nAttached files: " + ", ".join(str(path) for path in attachments)
        if "voice" in message:
            prompt += (
                "\nThe attached OGG file is a voice note from the owner. "
                "Transcribe it first, then answer the request in the same language."
            )
        prompt += (
            "\n\nTelegram interface: when a generated file should be delivered to the phone, "
            "put its path on a separate line in exactly this form: TELEGRAM_FILE: /path/to/file. "
            "Files outside the configured directories will be rejected."
        )
        if chat_id in self.copilot_processes and self.copilot_processes[chat_id].poll() is None:
            self.telegram.send_text(
                chat_id, "Copilot is still working on the previous message. Wait or tap Cancel."
            )
            return
        self.telegram.typing(chat_id)
        self.state.append_history(chat_id, "you", prompt)
        self._start_copilot(chat_id, prompt, attachments)

    def _download_attachments(self, chat_id: int, message: dict[str, Any]) -> list[Path]:
        candidates = []
        for key in ("document", "video", "audio", "voice"):
            if key in message:
                extension = "ogg" if key == "voice" else "m4a" if key == "audio" else "bin"
                candidates.append(
                    (message[key], message[key].get("file_name", f"{key}.{extension}"))
                )
        if "photo" in message and message["photo"]:
            photo = max(message["photo"], key=lambda item: item.get("file_size", 0))
            candidates.append((photo, "photo.jpg"))

        directory = self.incoming / str(chat_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        paths = []
        for remote, raw_name in candidates:
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", str(raw_name))[:180]
            path = directory / f"{uuid.uuid4().hex}-{safe_name}"
            paths.append(self.telegram.download(str(remote["file_id"]), path))
        return paths

    def _run_copilot(self, chat_id: int, prompt: str, attachments: list[Path]) -> tuple[str, list[str]]:
        session = self.state.session(chat_id, self.state.session_id(chat_id))
        if not session:
            raise RuntimeError("The active Copilot session could not be found.")
        command = self._copilot_base_command(session, prompt)
        for path in attachments:
            command.extend(["--attachment", str(path)])
        environment = os.environ.copy()
        environment.pop("TELEGRAM_BOT_TOKEN", None)
        try:
            result = subprocess.run(
                command,
                cwd=self.repository,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Copilot timed out after {self.timeout} seconds.") from exc
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip() or f"exit status {result.returncode}"
            raise RuntimeError(f"Copilot failed: {detail[-2000:]}")
        response = result.stdout.strip()
        marked_files = FILE_MARKER.findall(response)
        return response, marked_files

    def _start_copilot(self, chat_id: int, prompt: str, attachments: list[Path]) -> None:
        session = self.state.session(chat_id, self.state.session_id(chat_id))
        if not session:
            raise RuntimeError("The active Copilot session could not be found.")
        command = self._copilot_base_command(session, prompt)
        for path in attachments:
            command.extend(["--attachment", str(path)])
        environment = os.environ.copy()
        environment.pop("TELEGRAM_BOT_TOKEN", None)
        process = subprocess.Popen(
            command,
            cwd=self.repository,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.copilot_processes[chat_id] = process
        status_message = self.telegram.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": "Copilot is working…",
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": "🛑 Cancel request", "callback_data": "cancel_copilot"}]
                    ]
                },
            },
        )
        status_message_id = int(status_message.get("message_id", 0))
        threading.Thread(
            target=self._finish_copilot,
            args=(chat_id, process, status_message_id),
            daemon=True,
        ).start()

    def _finish_copilot(
        self, chat_id: int, process: subprocess.Popen[str], status_message_id: int
    ) -> None:
        try:
            stdout, stderr = process.communicate(timeout=self.timeout)
            if process.returncode:
                if process.returncode < 0:
                    self.telegram.edit_text(chat_id, status_message_id, "🛑 Copilot request stopped.")
                    return
                detail = stderr.strip() or stdout.strip() or f"exit status {process.returncode}"
                self.telegram.edit_text(chat_id, status_message_id, "❌ Copilot request failed.")
                self.telegram.send_text(chat_id, f"Copilot failed: {detail[-2000:]}")
                return
            response = stdout.strip()
            cleaned_response = FILE_MARKER.sub("", response).strip()
            self.state.append_history(chat_id, "copilot", cleaned_response)
            self.telegram.edit_text(chat_id, status_message_id, "✅ Copilot response ready.")
            self.telegram.send_text(chat_id, cleaned_response)
            if cleaned_response:
                token = hashlib.sha256(
                    f"{chat_id}:{time.time()}:{cleaned_response}".encode()
                ).hexdigest()[:24]
                self.voice_texts[token] = cleaned_response[:3000]
                self.telegram.request(
                    "sendMessage",
                    {
                        "chat_id": chat_id,
                        "text": "Reply options:",
                        "reply_markup": {
                            "inline_keyboard": [
                                [{"text": "🔊 Voice reply", "callback_data": f"speak:{token}"}]
                            ]
                        },
                    },
                )
            for raw_path in FILE_MARKER.findall(response)[:5]:
                try:
                    self.telegram.send_file(chat_id, resolve_send_path(raw_path, self.roots))
                except ValueError as exc:
                    self.telegram.send_text(chat_id, f"Skipped file: {exc}")
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            self.telegram.edit_text(chat_id, status_message_id, "⏱ Copilot request timed out.")
            self.telegram.send_text(chat_id, f"Copilot timed out after {self.timeout} seconds.")
        except Exception:
            LOG.exception("Copilot background request failed.")
            self.telegram.send_text(chat_id, "Copilot request failed unexpectedly.")
        finally:
            if self.copilot_processes.get(chat_id) is process:
                self.copilot_processes.pop(chat_id, None)

    def _start_voice_reply(self, chat_id: int, text: str) -> None:
        threading.Thread(
            target=self._make_voice_reply,
            args=(chat_id, text),
            daemon=True,
        ).start()

    def _make_voice_reply(self, chat_id: int, text: str) -> None:
        output_dir = self.incoming / str(chat_id) / "voice"
        output_dir.mkdir(parents=True, exist_ok=True)
        script = output_dir / f"{uuid.uuid4().hex}.txt"
        script.write_text(text[:3000], encoding="utf-8")
        source_id = uuid.uuid4().hex
        work_id = f"{source_id}-offline"
        audio_dir = output_dir / work_id
        try:
            python = self.repository / "venv-tts/bin/python"
            if not python.exists():
                raise RuntimeError("The local TTS environment is unavailable.")
            result = subprocess.run(
                [
                    str(python),
                    "scripts/generate_tts_offline.py",
                    str(script),
                    "--video-id",
                    work_id,
                    "--output-dir",
                    str(audio_dir),
                    "--speed",
                    "1.0",
                ],
                cwd=self.repository,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=900,
                check=False,
            )
            if result.returncode:
                raise RuntimeError(result.stdout[-2000:] or "TTS failed")
            wav = audio_dir / "marathi-full.wav"
            voice = audio_dir / "reply.ogg"
            ffmpeg = subprocess.run(
                ["ffmpeg", "-y", "-i", str(wav), "-c:a", "libopus", "-b:a", "48k", str(voice)],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=120,
                check=False,
            )
            if ffmpeg.returncode or not voice.exists():
                raise RuntimeError("Could not convert the voice reply to Telegram audio.")
            self.telegram.send_voice(chat_id, voice)
        except Exception as exc:
            LOG.exception("Voice reply generation failed.")
            self.telegram.send_text(chat_id, f"Voice reply could not be generated: {exc}")

    def _show_sessions(self, chat_id: int) -> None:
        try:
            self._sync_remote_sessions(chat_id)
        except CopilotSessionError as exc:
            LOG.warning("Could not sync cloud sessions: %s", exc)
            self.telegram.send_text(
                chat_id,
                f"Local chats are available, but cloud sessions could not be loaded: {exc}",
            )
        self.telegram.send_session_menu(
            chat_id, self.state.visible_sessions(chat_id), self.state.session_id(chat_id)
        )

    def _show_session_controls(self, chat_id: int, session_id: str) -> None:
        session = next(
            (item for item in self.state.sessions(chat_id) if item["id"] == session_id), None
        )
        if not session:
            self.telegram.send_text(chat_id, "That chat no longer exists.")
            return
        pin_text = "📌 Unpin" if session.get("pinned") else "📌 Pin"
        self.telegram.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": f"Manage {session.get('name', 'chat')}",
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": "✏ Rename", "callback_data": f"rename_session:{session_id}"}],
                        [{"text": pin_text, "callback_data": f"pin_session:{session_id}"}],
                        [{"text": "🗄 Archive", "callback_data": f"archive_session:{session_id}"}],
                    ]
                },
            },
        )

    def _file_from_token(self, chat_id: int, token: str) -> Path | None:
        candidates = recent_media_files(self.roots, limit=500)
        candidates.extend(
            path for path in self.pipeline_jobs.output_files(chat_id) if path not in candidates
        )
        return next(
            (
                path
                for path in candidates
                if hashlib.sha256(str(path).encode()).hexdigest()[:24] == token
            ),
            None,
        )

    def _configure_template(self, chat_id: int, text: str) -> None:
        parts = text.split()
        if len(parts) < 3 or parts[1] not in FLOW_NAMES:
            self.telegram.send_text(
                chat_id,
                "Usage: /template <online|offline|character> key=value\n"
                "Examples: /template character target_minutes=30 hero_clips=4\n"
                "/template offline formats=landscape,portrait",
            )
            return
        flow = parts[1]
        values: dict[str, Any] = {}
        try:
            for item in parts[2:]:
                key, raw = item.split("=", 1)
                if key == "formats":
                    formats = raw.split(",")
                    if any(value not in {"landscape", "portrait"} for value in formats):
                        raise ValueError("formats must be landscape and/or portrait")
                    values[key] = formats
                elif key in {"target_minutes", "hero_clips"}:
                    values[key] = int(raw)
                elif key == "title":
                    values[key] = raw
                else:
                    raise ValueError(f"unknown template option: {key}")
            self.state.set_template(chat_id, flow, values)
            self.telegram.send_main_menu(
                chat_id, f"{FLOW_NAMES[flow]} template saved: {json.dumps(values)}"
            )
        except ValueError as exc:
            self.telegram.send_text(chat_id, f"Invalid template: {exc}")

    def _history_preview(self, chat_id: int, session_id: str) -> str:
        session = self.state.session(chat_id, session_id)
        if session and session.get("source") == "remote":
            summary = self._session_summary(session)
            return (
                f"Cloud chat resumed: {session.get('name', 'Cloud session')}\n\n"
                f"Last messages:\n{summary}\n\nContinue by sending your next message."
            )
        history = self.state.history(chat_id, session_id)
        if not history:
            return "Chat switched. No messages have been recorded for this chat yet."
        lines = ["Latest conversation in this chat:"]
        for item in history[-6:]:
            role = "You" if item.get("role") == "you" else "Copilot"
            text = str(item.get("text", "")).replace("\n", " ")
            lines.append(f"\n{role}: {text[:700]}")
        lines.append("\nContinue by sending your next message.")
        return "".join(lines)

    def _show_status(self, chat_id: int) -> None:
        sessions = self.state.sessions(chat_id)
        self.telegram.send_main_menu(
            chat_id,
            f"Repository: {self.repository}\n"
            f"Chats: {len(sessions)}\n"
            f"Active Copilot session: {self.state.session_id(chat_id)}",
        )

    @staticmethod
    def _help_text() -> str:
        return (
            "Send a message or media attachment to use Copilot.\n\n"
            "/sessions switch between saved chats\n"
            "/cloud-sessions refresh cloud Copilot sessions\n"
            "/new start a new chat\n"
            "/rename <name> rename the active chat\n"
            "/status show active chat\n"
            "/files download recent generated media\n"
            "/find <name/type> search files\n"
            "/send <path> send an approved file\n"
            "/template <flow> key=value save pipeline defaults\n"
            "/speak <text> generate an optional voice reply\n"
            "/pipeline start an online, offline, or character flow\n"
            "/online <YouTube URL>, /offline <YouTube URL>, or /character <premise>\n"
            "/progress track pipeline runs"
        )

    def _launch_pipeline(
        self, chat_id: int, flow: str, source: str, confirmed: bool = False
    ) -> None:
        warnings = self.pipeline_jobs.preflight(flow)
        hard_warnings = [
            warning
            for warning in warnings
            if "missing" in warning.lower()
            or "low disk" in warning.lower()
            or "unavailable" in warning.lower()
        ]
        if hard_warnings and not confirmed:
            self.pipeline_inputs[chat_id] = {"flow": flow, "source": source}
            self.telegram.request(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": "Pipeline preflight needs confirmation:\n• " + "\n• ".join(warnings),
                    "reply_markup": {
                        "inline_keyboard": [
                            [{"text": "▶ Start anyway", "callback_data": "confirm_pipeline"}],
                            [{"text": "✖ Cancel", "callback_data": "help"}],
                        ]
                    },
                },
            )
            return
        options = self.state.template(chat_id, flow)
        run = self.pipeline_jobs.launch(chat_id, flow, source, options=options)
        warning_text = "\nWarnings:\n• " + "\n• ".join(warnings) if warnings else ""
        self.telegram.send_main_menu(
            chat_id,
            f"{FLOW_NAMES[flow]} started for:\n{source[:300]}\n"
            f"Run ID: {run['id']}{warning_text}",
        )
        self._show_pipeline(chat_id, run["id"])

    def _send_file_page(self, chat_id: int, kind: str, offset: int) -> None:
        files = filter_media_files(
            recent_media_files(self.roots, limit=500),
            kind="" if kind == "all" else kind,
        )
        page_size = 10
        page = files[offset : offset + page_size]
        navigation: dict[str, str] = {}
        if offset:
            navigation["⬅ Previous"] = f"filepage:{kind}:{max(0, offset - page_size)}"
        if offset + page_size < len(files):
            navigation["Next ➡"] = f"filepage:{kind}:{offset + page_size}"
        navigation["🖼 Images"] = "files_kind:image"
        navigation["🎬 Videos"] = "files_kind:video"
        navigation["🔊 Audio"] = "files_kind:audio"
        self.telegram.send_file_menu(
            chat_id,
            page,
            title=f"{kind.title()} files {offset + 1 if page else 0}-"
            f"{min(offset + page_size, len(files))} of {len(files)}",
            navigation=navigation,
        )

    def _show_pipeline(self, chat_id: int, run_id: str) -> None:
        try:
            run = self.pipeline_jobs.get(run_id, chat_id)
            self.telegram.send_pipeline_details(
                chat_id, run, self.pipeline_jobs.details(run), self.pipeline_jobs.progress_text(run)
            )
            self.pipeline_jobs.save()
        except PipelineError as exc:
            self.telegram.send_text(chat_id, str(exc))

    def _send_pipeline_notifications(self) -> None:
        for chat_id, run, _ in self.pipeline_jobs.poll_notifications():
            try:
                details = self.pipeline_jobs.details(run)
                self.telegram.send_pipeline_details(
                    chat_id,
                    run,
                    details,
                    self.pipeline_jobs.progress_text(run),
                )
                self.pipeline_jobs.save()
                self._send_pipeline_outputs_once(chat_id, run, details)
            except TelegramError:
                LOG.exception("Could not send pipeline progress notification.")

    def _send_pipeline_outputs_once(
        self, chat_id: int, run: dict[str, Any], details: dict[str, Any]
    ) -> None:
        if details["status"] not in {"completed", "pending_quota", "failed"}:
            return
        key = f"{details['status']}:{details['status'] != 'completed'}"
        if run.get("terminal_notification") == key:
            return
        if details["status"] == "completed":
            self.telegram.send_text(chat_id, "Pipeline completed. Sending generated previews:")
            for path in self.pipeline_jobs.run_output_files(run):
                if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".mp4"}:
                    self.telegram.send_media_preview(chat_id, path)
            preferred = [
                path
                for path in self.pipeline_jobs.run_output_files(run)
                if path.suffix.lower() in {".mp4", ".png", ".jpg", ".jpeg"}
            ]
            for path in preferred[:3]:
                if path.stat().st_size <= MAX_TELEGRAM_FILE_BYTES:
                    self.telegram.send_file(chat_id, path)
        elif details["status"] == "pending_quota":
            self.telegram.send_text(
                chat_id,
                "Pipeline paused because quota is unavailable. Re-run the same source after quota returns.",
            )
        else:
            self.telegram.send_text(
                chat_id, "Pipeline failed. Open /progress for its final stage and log path."
            )
        run["terminal_notification"] = key
        self.pipeline_jobs._save()

    def _review_pipeline_gate(self, chat_id: int, run_id: str, gate: str) -> None:
        run = self.pipeline_jobs.get(run_id, chat_id)
        details = self.pipeline_jobs.details(run)
        outputs = details["outputs"]
        review_files: list[Path] = []
        if gate == "script":
            candidates = [
                outputs.get("marathi_script"),
                outputs.get("editorial_review"),
            ]
        else:
            candidates = [outputs.get("references"), outputs.get("thumbnail")]
        for value in candidates:
            if isinstance(value, str) and Path(value).is_file():
                review_files.append(Path(value))
        for path in review_files:
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".mp4"}:
                self.telegram.send_media_preview(chat_id, path)
            elif path.stat().st_size <= 20_000:
                self.telegram.send_text(
                    chat_id, f"{path.name}:\n{path.read_text(encoding='utf-8')[:3500]}"
                )
            else:
                self.telegram.send_file(chat_id, path)
        if gate == "references" and outputs.get("references"):
            manifest_path = Path(outputs["references"])
            if manifest_path.exists() and manifest_path.suffix.lower() == ".json":
                try:
                    references = json.loads(manifest_path.read_text(encoding="utf-8"))
                    for item in references.get("references", []):
                        image = item.get("image")
                        if image and Path(image).is_file():
                            self.telegram.send_media_preview(chat_id, Path(image))
                except json.JSONDecodeError:
                    LOG.warning("Invalid reference manifest: %s", manifest_path)
        self.telegram.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": f"Review the {gate} artifacts above, then choose:",
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": f"✅ Approve {gate}", "callback_data": f"approve:{run_id}:{gate}"}],
                        [{"text": "💬 Request changes", "callback_data": f"changes:{run_id}:{gate}"}],
                    ]
                },
            },
        )


def is_youtube_url(text: str) -> bool:
    parsed = urlparse(text.strip())
    host = (parsed.hostname or "").lower()
    return parsed.scheme in {"http", "https"} and (
        host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")
    )


def attachments_if_present(message: dict[str, Any]) -> bool:
    return any(key in message for key in ("document", "video", "audio", "voice", "photo"))


def filter_media_files(files: list[Path], query: str = "", kind: str = "") -> list[Path]:
    query = query.lower().strip()
    kind = kind.lower().strip()
    images = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    videos = {".mp4", ".mov", ".mkv", ".webm"}
    audio = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
    allowed = images if kind == "image" else videos if kind == "video" else audio if kind == "audio" else set()
    return [
        path
        for path in files
        if (not query or query in path.name.lower() or query in str(path.parent).lower())
        and (not allowed or path.suffix.lower() in allowed)
    ]

def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        CopilotTelegramBot().run()
    except ConfigurationError as exc:
        LOG.error("Configuration error: %s", exc)
        return 2
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
