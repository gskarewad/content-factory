"""Gemini story planning with Pydantic Structured Outputs and atomic checkpoints."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Protocol

import yaml

from pipeline.schemas import DramaPlan, PlannerRequest


ROOT = Path(__file__).resolve().parents[1]


class GenerateModels(Protocol):
    def generate_content(self, **kwargs: Any) -> Any:
        """Generate one structured Gemini response."""


class GeminiPlanner:
    """Create and checkpoint a validated long-form drama plan."""

    def __init__(
        self,
        config: dict[str, Any],
        client: Any | None = None,
        models: GenerateModels | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.models = models or getattr(client, "models", None)

    @classmethod
    def from_config_file(
        cls,
        config_path: Path = ROOT / "configs" / "config.yaml",
        client: Any | None = None,
    ) -> "GeminiPlanner":
        with Path(config_path).open("r", encoding="utf-8") as stream:
            config = yaml.safe_load(stream)
        if not isinstance(config, dict):
            raise ValueError("config.yaml must contain a mapping")
        return cls(config=config, client=client)

    def plan(
        self,
        request: PlannerRequest,
        output_path: Path | None = None,
        force: bool = False,
    ) -> DramaPlan:
        """Return a cached plan or create one using mock or Gemini production mode."""
        request = PlannerRequest.model_validate(request)
        if output_path is not None:
            output_path = Path(output_path)
            signature_path = output_path.with_suffix(".signature.json")
            request_signature = self._request_signature(request)
            if output_path.is_file() and not force:
                if not signature_path.is_file():
                    raise RuntimeError(
                        "Existing script.json has no request signature; "
                        "use force=True after reviewing the plan."
                    )
                signature = json.loads(signature_path.read_text(encoding="utf-8"))
                cached = DramaPlan.model_validate_json(
                    output_path.read_text(encoding="utf-8")
                )
                if signature.get("request_sha256") == request_signature:
                    return cached
                raise RuntimeError(
                    "Existing script.json belongs to a different planning request; "
                    "use force=True or another workspace."
                )

        mode = str(self.config.get("mode", "mock")).lower()
        if mode == "mock":
            plan = self._mock_plan(request)
        elif mode == "production":
            plan = self._gemini_plan(request)
        else:
            raise ValueError("mode must be either 'mock' or 'production'")

        if output_path is not None:
            self._atomic_write(output_path, plan.model_dump_json(indent=2))
            self._atomic_write(
                signature_path,
                json.dumps(
                    {"request_sha256": request_signature, "schema_version": plan.schema_version},
                    indent=2,
                ),
            )
        return plan

    def _gemini_plan(self, request: PlannerRequest) -> DramaPlan:
        if self.models is None:
            self.client = self._create_client()
            self.models = self.client.models

        try:
            from google.genai import types
        except ImportError as exc:
            raise RuntimeError(
                "google-genai is required in production mode; install it from requirements.txt"
            ) from exc

        gemini = self.config.get("gemini", {})
        retries = int(gemini.get("retry_attempts", 3))
        if retries < 1:
            raise ValueError("gemini.retry_attempts must be positive")
        instruction = self._build_prompt(request)
        last_error: Exception | None = None
        for attempt in range(retries):
            try:
                response = self.models.generate_content(
                    model=str(gemini.get("model", "gemini-3.5-flash-lite")),
                    contents=instruction,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=DramaPlan,
                        temperature=float(gemini.get("temperature", 0.7)),
                        max_output_tokens=int(gemini.get("max_output_tokens", 32768)),
                    ),
                )
                payload = self._response_payload(response)
                plan = DramaPlan.model_validate(payload)
                if request.target_minutes < 1:
                    minimum_words = max(1, round(request.target_minutes * 60 * 1.6))
                    maximum_words = max(minimum_words, round(request.target_minutes * 60 * 2.7))
                    actual_words = sum(
                        len(line.text.split())
                        for scene in plan.scenes
                        for line in scene.dialogue
                    )
                    if (
                        not minimum_words <= actual_words <= maximum_words
                        or not any(scene.shot_type == "i2v" for scene in plan.scenes)
                    ):
                        correction = self._repair_short_plan(
                            plan,
                            request,
                            types,
                            model=str(gemini.get("model", "gemini-3.5-flash-lite")),
                            temperature=float(gemini.get("temperature", 0.7)),
                            max_output_tokens=int(gemini.get("max_output_tokens", 32768)),
                        )
                        corrected_words = sum(
                            len(line.text.split())
                            for scene in correction.scenes
                            for line in scene.dialogue
                        )
                        if not minimum_words <= corrected_words <= maximum_words:
                            raise ValueError(
                                f"Repaired plan has {corrected_words} dialogue words; "
                                f"short videos require {minimum_words}-{maximum_words}"
                            )
                        if not any(scene.shot_type == "i2v" for scene in correction.scenes):
                            raise ValueError("Repaired short plan still lacks an i2v scene")
                        plan = correction
                return plan
            except Exception as exc:
                last_error = exc
                if attempt + 1 == retries:
                    break
                instruction = (
                    self._build_prompt(request)
                    + "\n\nCORRECTION FOR THE PREVIOUS INVALID RESPONSE:\n"
                    + str(exc)
                    + "\nReturn a new structured plan that fixes this issue exactly."
                )
                time.sleep(2 ** attempt)
        raise RuntimeError(f"Gemini planner failed after {retries} attempts: {last_error}") from last_error

    def _repair_short_plan(
        self,
        plan: DramaPlan,
        request: PlannerRequest,
        types: Any,
        *,
        model: str,
        temperature: float,
        max_output_tokens: int,
    ) -> DramaPlan:
        target_words = round(request.target_minutes * 60 * 2.2)
        minimum_words = round(request.target_minutes * 60 * 1.6)
        maximum_words = round(request.target_minutes * 60 * 2.7)
        prompt = (
            "Repair this valid drama plan for a spoken-video timing requirement. Preserve the premise, "
            "characters, scene order, immutable visual descriptions, and story facts. Rewrite dialogue only "
            f"so the complete script has {minimum_words}-{maximum_words} words in total (target {target_words}). "
            "Do not make the prompt or image descriptions longer. Preserve 6-8 concise dialogue lines. "
            "Make at least one decisive reaction/action scene shot_type 'i2v' with a valid motion_prompt; "
            "all other scenes may remain ken_burns. Return the complete DramaPlan JSON.\n\n"
            + plan.model_dump_json()
        )
        response = self.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=DramaPlan,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
            ),
        )
        return DramaPlan.model_validate(self._response_payload(response))

    @staticmethod
    def _create_client() -> Any:
        try:
            from dotenv import load_dotenv

            load_dotenv(ROOT / ".env")
        except ImportError:
            pass
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is required for production planning")
        from google import genai

        return genai.Client(api_key=key)

    @staticmethod
    def _response_payload(response: Any) -> Any:
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, DramaPlan):
            return parsed
        if parsed is not None:
            if hasattr(parsed, "model_dump"):
                return parsed.model_dump()
            return parsed
        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("Gemini returned neither parsed structured output nor JSON text")
        return json.loads(text)

    @staticmethod
    def _build_prompt(request: PlannerRequest) -> str:
        mode_instruction = (
            "Rewrite and adapt the supplied transcript into an original, coherent drama. "
            "Do not copy it verbatim; preserve only user-approved facts and story beats."
            if request.source_transcript
            else "Create an original drama. Avoid copyrighted characters and existing plots."
        )
        transcript = request.source_transcript or ""
        if request.target_minutes < 1:
            scene_guidance = (
                "This is a short production smoke test. Use 2-3 scenes and write only enough dialogue "
                f"for approximately {round(request.target_minutes * 60)} seconds. "
                f"Write 6-8 dialogue lines totaling between {round(request.target_minutes * 60 * 1.6)} and "
                f"{round(request.target_minutes * 60 * 2.7)} words in total, not per line. This is a "
                "hard total-word budget so normal narration plus pauses fills the duration. At least one "
                "scene must be shot_type i2v."
            )
        else:
            scene_guidance = (
                "Build 2-4 stable acts with a strong hook, escalating conflict, revelations, and resolution. "
                "Use 8-30 scenes, depending on target duration. Use each scene for 1-3 minutes where practical."
            )
        return f"""
You are the showrunner for a long-form {request.language} YouTube drama.
{mode_instruction}

Hard requirements:
- Target approximately {request.target_minutes} minutes of dialogue.
- {scene_guidance}
- Every visible character description must be deterministic and immutable across every image prompt:
  exact face, approximate age, body type, hairstyle, outfit, colors, jewelry, and identifying marks.
- Every image_prompt must explicitly inject the full visual_description for each visible character.
  Do not refer only to a character name.
- Use shot_type "ken_burns" for ordinary dialogue and "i2v" only for decisive reactions/action.
- For i2v, motion_prompt must describe a physically plausible 3-5 second action. Never request
  lip-sync, a scene-wide story change, or more than one major action.
- Dialogue must be natural spoken text, grouped into short lines, with emotion and pause_ms.
- voice_engine must be "kokoro" for fixed voices or "qwen3_tts" with an assets/voices/*.wav path.
- For English Kokoro voices, use a valid built-in voice ID such as "af_heart" or "am_adam".
- Audio manifest must include one background-music mood cue per act and only useful SFX cues.
- SFX after_dialogue_index is zero-based.
- Output only the structured schema requested by the API. Do not include markdown fences.

Premise:
{request.premise}

Rewrite instructions:
{request.rewrite_instructions or "None"}

Source transcript:
{transcript[:80000]}
""".strip()

    @staticmethod
    def _mock_plan(request: PlannerRequest) -> DramaPlan:
        scene_count = int(min(4, max(2, request.target_minutes // 10)))
        characters = [
            {
                "id": "lead",
                "name": "Aarav",
                "role": "reluctant protagonist",
                "visual_description": (
                    "Indian man in his early thirties, lean athletic build, sharp jaw, black swept-back "
                    "hair, charcoal suit, white shirt, no tie, small scar above the left eyebrow"
                ),
                "voice_engine": "kokoro",
                "voice_id_or_ref_wav": "am_adam",
            },
            {
                "id": "partner",
                "name": "Meera",
                "role": "contract partner with a secret",
                "visual_description": (
                    "Indian woman in her late twenties, oval face, expressive brown eyes, long wavy black "
                    "hair, deep maroon embroidered dress, slim gold necklace, red bindi"
                ),
                "voice_engine": "qwen3_tts",
                "voice_id_or_ref_wav": "assets/voices/meera-reference.wav",
            },
        ]
        scenes = []
        for index in range(scene_count):
            is_dramatic = index == 1
            scenes.append({
                "scene_id": f"scene_{index + 1:03d}",
                "act": 1 + (index >= scene_count // 2),
                "location_prompt": "modern Mumbai penthouse, monsoon rain on floor-to-ceiling windows, warm lamps",
                "camera_angle": "medium two-shot over the shoulder" if not is_dramatic else "close-up at eye level",
                "shot_type": "i2v" if is_dramatic else "ken_burns",
                "image_prompt": (
                    f"{characters[0]['visual_description']}; {characters[1]['visual_description']}; "
                    "modern Mumbai penthouse, monsoon rain outside, cinematic realistic photography, "
                    "soft practical light, 16:9 composition, no text"
                ),
                "motion_prompt": (
                    "Meera slowly looks toward Aarav as rain reflects across the window; subtle facial reaction."
                    if is_dramatic else ""
                ),
                "dialogue": [
                    {
                        "character_id": "lead",
                        "emotion": "controlled suspicion",
                        "text": f"यह बात इतनी आसान नहीं है, मीरा। अभी और कितना सच छुपाओगी?",
                        "pause_ms": 500,
                    },
                    {
                        "character_id": "partner",
                        "emotion": "defensive but vulnerable",
                        "text": "सच सुनाने से पहले आज की रात में जो हुआ, उसे याद करना पड़ेगा।",
                        "pause_ms": 700,
                    },
                ],
            })
        max_act = max(scene["act"] for scene in scenes)
        return DramaPlan.model_validate({
            "schema_version": "1.0",
            "metadata": {
                "title": "कॉन्ट्रैक्ट के बाद का सच",
                "genre": "romantic drama",
                "premise": request.premise,
                "target_minutes": request.target_minutes,
                "language": request.language,
            },
            "characters": characters,
            "scenes": scenes,
            "audio_layout": {
                "music_cues": [
                    {
                        "act": act,
                        "mood_tags": ["tension", "rain", "romantic"] if act == 1 else ["reveal", "emotional"],
                        "filename": "auto",
                        "volume_db": -22,
                    }
                    for act in range(1, max_act + 1)
                ],
                "sfx_cues": [
                    {
                        "scene_id": scenes[0]["scene_id"],
                        "after_dialogue_index": 0,
                        "description": "distant thunder and rain swell",
                        "filename": "auto",
                        "volume_db": -12,
                    }
                ],
                "subtitles": {},
            },
        })

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(content + "\n", encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    def _request_signature(request: PlannerRequest) -> str:
        payload = request.model_dump(mode="json")
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


def plan_project(
    premise: str,
    project_dir: Path,
    *,
    source_transcript: str | None = None,
    rewrite_instructions: str = "",
    target_minutes: int | None = None,
    config_path: Path = ROOT / "configs" / "config.yaml",
    client: Any | None = None,
    force: bool = False,
) -> DramaPlan:
    """Convenience entry point used by the future pipeline orchestrator."""
    planner = GeminiPlanner.from_config_file(config_path, client=client)
    project = planner.config.get("project", {})
    request = PlannerRequest(
        premise=premise,
        target_minutes=target_minutes or int(project.get("target_minutes", 30)),
        language=str(project.get("language", "hi")),
        source_transcript=source_transcript,
        rewrite_instructions=rewrite_instructions,
    )
    return planner.plan(request, Path(project_dir) / "script.json", force=force)

