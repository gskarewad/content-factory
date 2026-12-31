#!/usr/bin/env python3
"""Launch and track content-factory pipelines for the Telegram bot."""

from __future__ import annotations

import json
import hashlib
import os
import signal
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


FLOW_NAMES = {
    "online": "Online flow",
    "offline": "Offline flow",
    "character": "Character/story flow",
}
EXPECTED_STAGES = {"online": 12, "offline": 12, "character": 17}


class PipelineError(RuntimeError):
    pass


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)
    path.chmod(0o600)


def _is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        if stat_path.read_text(encoding="utf-8").split()[2] == "Z":
            return False
    except OSError:
        return False
    return True


def validate_pipeline_source(flow: str, source: str) -> str:
    source = source.strip()
    if not source:
        raise PipelineError("Provide a YouTube URL or story premise.")
    if flow in {"online", "offline"}:
        parsed = urlparse(source)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not (
            host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")
        ):
            raise PipelineError("The online and offline flows require a YouTube URL.")
    elif flow != "character":
        raise PipelineError("Unknown pipeline flow.")
    elif source.startswith(("http://", "https://")):
        raise PipelineError("The character flow needs a story premise, not a URL.")
    return source


class PipelineJobs:
    def __init__(self, repository: Path, state_path: Path):
        self.repository = repository.resolve()
        self.state_path = state_path
        self.state: dict[str, Any] = {"runs": []}
        if state_path.exists():
            self.state.update(json.loads(state_path.read_text(encoding="utf-8")))

    def _save(self) -> None:
        _save_json(self.state_path, self.state)

    def save(self) -> None:
        self._save()

    def launch(
        self,
        chat_id: int,
        flow: str,
        source: str,
        approval: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        source = validate_pipeline_source(flow, source)
        options = dict(options or {})
        active = [
            run
            for run in self.state["runs"]
            if self._runtime_status(run) in {"running", "launching"}
        ]
        if active:
            raise PipelineError(
                f"{FLOW_NAMES.get(active[0]['flow'], 'A pipeline')} is already running. "
                "Cancel it or wait for it to finish."
            )

        if flow == "online":
            python = self.repository / "venv/bin/python"
            command = [str(python if python.exists() else Path(sys.executable)),
                       "scripts/run_pipeline.py", source]
            if options.get("title"):
                command.extend(["--title", str(options["title"])])
        elif flow == "offline":
            python = self.repository / "venv-offline/bin/python"
            if not python.exists():
                raise PipelineError("Offline environment is missing. Run ./setup_offline.sh on the VM.")
            command = [str(python), "scripts/run_pipeline_offline.py", source]
            if options.get("formats"):
                command.extend(["--formats", *[str(value) for value in options["formats"]]])
        else:
            command = [str(self._interpreter("tts")), "scripts/run_story_pipeline.py", source]
            command.extend(["--target-minutes", str(options.get("target_minutes", 30))])
            command.extend(["--hero-clips", str(options.get("hero_clips", 4))])
            if approval:
                command.extend(["--approve", approval])

        log_dir = self.repository / "logs" / "telegram-pipelines"
        log_dir.mkdir(parents=True, exist_ok=True)
        run_id = uuid.uuid4().hex[:12]
        log_path = log_dir / f"{run_id}-{flow}.log"
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                command,
                cwd=self.repository,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
        run = {
            "id": run_id,
            "chat_id": chat_id,
            "flow": flow,
            "source": source,
            "pid": process.pid,
            "log": str(log_path),
            "started_at": time.time(),
            "last_notification": "",
            "approval": approval,
            "options": options,
            "manifest": None,
        }
        self.state["runs"].append(run)
        self._save()
        return run

    def _interpreter(self, stage: str) -> Path:
        if stage == "tts":
            configured = self.repository / "venv-offline/bin/python"
            if configured.exists():
                return configured
        return Path(sys.executable)

    def runs_for_chat(self, chat_id: int, limit: int = 10) -> list[dict[str, Any]]:
        runs = [run for run in self.state["runs"] if int(run["chat_id"]) == chat_id]
        return list(reversed(runs[-limit:]))

    def discover_repository_jobs(
        self, chat_id: int, limit: int = 30
    ) -> list[dict[str, Any]]:
        jobs_dir = self.repository / "data/jobs"
        if not jobs_dir.exists():
            return self.runs_for_chat(chat_id, limit)

        known_manifests = {
            str(Path(run["manifest"]).resolve())
            for run in self.state["runs"]
            if run.get("manifest")
        }
        discovered = []
        for path in jobs_dir.glob("*.json"):
            if path.name.startswith("pending"):
                continue
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if str(path.resolve()) in known_manifests or not manifest:
                continue
            if manifest.get("flow") == "story":
                flow = "character"
                source = str(manifest.get("premise", "")).strip()
            elif manifest.get("flow") == "offline":
                flow = "offline"
                source = str(manifest.get("url", "")).strip()
            elif manifest.get("url"):
                flow = "online"
                source = str(manifest.get("url", "")).strip()
            else:
                continue
            if not source:
                continue
            run = {
                "id": "job-" + hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:10],
                "chat_id": chat_id,
                "flow": flow,
                "source": source,
                "pid": 0,
                "started_at": path.stat().st_mtime,
                "last_notification": "",
                "approval": None,
                "manifest": str(path.resolve()),
                "discovered": True,
            }
            self.state["runs"].append(run)
            discovered.append(run)
        if discovered:
            self._save()
        return self.runs_for_chat(chat_id, limit)

    def get(self, run_id: str, chat_id: int | None = None) -> dict[str, Any]:
        for run in self.state["runs"]:
            if run["id"] == run_id and (chat_id is None or int(run["chat_id"]) == chat_id):
                return run
        raise PipelineError("Pipeline run was not found.")

    def cancel(self, run_id: str, chat_id: int) -> dict[str, Any]:
        run = self.get(run_id, chat_id)
        pid = int(run.get("pid", 0))
        if not _is_running(pid):
            raise PipelineError("That pipeline is not running.")
        os.killpg(pid, signal.SIGTERM)
        run["cancel_requested_at"] = time.time()
        run["last_notification"] = ""
        self._save()
        return run

    def _runtime_status(self, run: dict[str, Any]) -> str:
        if run.get("cancel_requested_at") and not _is_running(int(run.get("pid", 0))):
            return "cancelled"
        if _is_running(int(run.get("pid", 0))):
            return "running"
        manifest = self._manifest(run)
        if manifest:
            return str(manifest.get("status", "finished"))
        return "failed"

    def _manifest(self, run: dict[str, Any]) -> dict[str, Any] | None:
        known = run.get("manifest")
        if known:
            path = Path(known)
            if path.exists():
                try:
                    return json.loads(path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    return None

        matches = []
        jobs = self.repository / "data/jobs"
        if not jobs.exists():
            return None
        for path in jobs.glob("*.json"):
            if path.name.startswith("pending"):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if run["flow"] == "character":
                matching = data.get("flow") == "story" and data.get("premise") == run["source"]
            elif run["flow"] == "offline":
                matching = data.get("flow") == "offline" and data.get("url") == run["source"]
            else:
                matching = data.get("flow") not in {"offline", "story"} and data.get("url") == run["source"]
            if matching:
                matches.append((path.stat().st_mtime, path, data))
        if not matches:
            return None
        _, path, data = max(matches)
        run["manifest"] = str(path)
        self._save()
        return data

    def details(self, run: dict[str, Any]) -> dict[str, Any]:
        manifest = self._manifest(run) or {}
        runtime_status = self._runtime_status(run)
        manifest_status = str(manifest.get("status") or runtime_status)
        if (
            int(run.get("pid", 0)) > 0
            and not _is_running(int(run["pid"]))
            and manifest_status == "running"
            and not run.get("cancel_requested_at")
        ):
            manifest_status = "interrupted"
        stages = manifest.get("stages", {})
        completed = sum(
            value.get("status") in {"completed", "skipped_existing", "disabled"}
            for value in stages.values()
        )
        total = max(len(stages), EXPECTED_STAGES.get(run["flow"], len(stages)))
        return {
            "status": (
                "cancelled"
                if run.get("cancel_requested_at") and runtime_status == "cancelled"
                else manifest_status
            ),
            "stages": stages,
            "completed": completed,
            "total": total,
            "awaiting_approval": manifest.get("awaiting_approval"),
            "outputs": manifest.get("outputs", {}),
            "error": manifest.get("error"),
        }

    def output_files(self, chat_id: int) -> list[Path]:
        files = []
        for run in self.runs_for_chat(chat_id, limit=100):
            for value in self.details(run)["outputs"].values():
                values = value if isinstance(value, list) else [value]
                for item in values:
                    path = Path(item) if isinstance(item, str) else None
                    if path and path.is_file() and path not in files:
                        files.append(path)
        return files

    @staticmethod
    def _artifact_paths(outputs: dict[str, Any]) -> list[Path]:
        paths = []
        for value in outputs.values():
            values = value if isinstance(value, list) else [value]
            for item in values:
                path = Path(item) if isinstance(item, str) else None
                if path and path.is_file() and path not in paths:
                    paths.append(path)
        return paths

    def run_output_files(self, run: dict[str, Any]) -> list[Path]:
        return self._artifact_paths(self.details(run)["outputs"])

    def resume_approval(self, run: dict[str, Any], approval: str) -> dict[str, Any]:
        details = self.details(run)
        if details["awaiting_approval"] != approval:
            raise PipelineError(f"This pipeline is not waiting for {approval} approval.")
        return self.launch(
            int(run["chat_id"]),
            run["flow"],
            run["source"],
            approval,
            run.get("options"),
        )

    def poll_notifications(self) -> list[tuple[int, dict[str, Any], str]]:
        notifications = []
        for run in self.state["runs"]:
            details = self.details(run)
            signature = json.dumps(
                {
                    "status": details["status"],
                    "stages": {
                        key: value.get("status") for key, value in details["stages"].items()
                    },
                    "awaiting": details["awaiting_approval"],
                },
                sort_keys=True,
            )
            if signature != run.get("last_notification") and (
                details["stages"] or details["status"] not in {"running", "launching"}
            ):
                run["last_notification"] = signature
                notifications.append((int(run["chat_id"]), run, signature))
        self._save()
        return notifications

    def progress_text(self, run: dict[str, Any]) -> str:
        details = self.details(run)
        status = details["status"]
        icons = {
            "completed": "✅",
            "skipped_existing": "✅",
            "disabled": "➖",
            "running": "⏳",
            "pending_quota": "⏸",
            "failed": "❌",
        }
        lines = [
            f"{FLOW_NAMES[run['flow']]} · {status.replace('_', ' ')}",
            f"Started: {self._format_time(float(run['started_at']))}",
            f"Elapsed: {self._format_duration(time.time() - float(run['started_at']))}",
        ]
        if details["total"]:
            percent = min(100, round(details["completed"] / details["total"] * 100))
            elapsed = max(0, time.time() - float(run["started_at"]))
            eta = (
                int(elapsed / details["completed"] * (details["total"] - details["completed"]))
                if details["completed"] and details["total"] > details["completed"]
                else 0
            )
            filled = round(percent / 10)
            lines.append(f"{'█' * filled}{'░' * (10 - filled)} {percent}%")
            lines.append(f"Stages: {details['completed']}/{details['total']} complete")
            if eta:
                lines.append(f"Estimated remaining: {self._format_duration(eta)}")
        for stage, value in details["stages"].items():
            stage_status = str(value.get("status", "pending"))
            lines.append(f"{icons.get(stage_status, '•')} {stage.replace('_', ' ').title()}: "
                         f"{stage_status.replace('_', ' ')}")
        if details["awaiting_approval"]:
            lines.append(f"\nReview required: {details['awaiting_approval']}")
        if details["error"]:
            lines.append(f"\nError: {details['error']}")
        lines.append(f"Run ID: {run['id']}")
        if run.get("log"):
            lines.append(f"Log: {run['log']}")
        return "\n".join(lines)

    def preflight(self, flow: str) -> list[str]:
        warnings = []
        free_gb = shutil.disk_usage(self.repository).free / 1024**3
        if free_gb < 10:
            warnings.append(f"Low disk space: {free_gb:.1f} GiB available.")
        if flow == "online" and not (self.repository / ".env").is_file():
            warnings.append("Online flow .env is missing.")
        if flow in {"offline", "character"}:
            if not (self.repository / "venv-offline/bin/python").exists():
                warnings.append("Offline Python environment is missing.")
            if flow == "character" and not (self.repository / "venv-tts/bin/python").exists():
                warnings.append("TTS environment is missing.")
            try:
                gpu = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,memory.free", "--format=csv,noheader"],
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
                if gpu.returncode:
                    warnings.append("GPU status unavailable; local generation may fail.")
                elif gpu.stdout.strip():
                    warnings.append("GPU: " + " / ".join(gpu.stdout.strip().splitlines()))
            except (OSError, subprocess.TimeoutExpired):
                warnings.append("GPU status unavailable; local generation may fail.")
        return warnings

    @staticmethod
    def _format_time(timestamp: float) -> str:
        from datetime import datetime

        return datetime.fromtimestamp(timestamp).astimezone().strftime("%Y-%m-%d %H:%M %z")

    @staticmethod
    def _format_duration(seconds: float) -> str:
        seconds = max(0, int(seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"{hours}h {minutes}m"
        if minutes:
            return f"{minutes}m {seconds}s"
        return f"{seconds}s"
