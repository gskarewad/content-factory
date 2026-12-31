"""Pydantic contracts shared by planning, generation, and assembly stages."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


VoiceEngine = Literal["kokoro", "qwen3_tts"]
ShotType = Literal["ken_burns", "i2v"]


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Character(StrictSchema):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=1, max_length=200)
    visual_description: str = Field(
        min_length=20,
        description="Immutable face, age, build, clothing, palette, and identifying traits.",
    )
    voice_engine: VoiceEngine
    voice_id_or_ref_wav: str = Field(
        min_length=1,
        description="Kokoro voice ID or a path to a Qwen reference WAV.",
    )

    @model_validator(mode="after")
    def validate_voice_reference(self) -> "Character":
        if self.voice_engine == "qwen3_tts":
            value = self.voice_id_or_ref_wav.casefold()
            if not value.endswith(".wav"):
                raise ValueError("qwen3_tts requires a .wav reference path")
        return self


class DialogueLine(StrictSchema):
    character_id: str = Field(min_length=1)
    emotion: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=2000)
    pause_ms: int = Field(default=250, ge=0, le=5000)


class Scene(StrictSchema):
    scene_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z][A-Za-z0-9_-]*$")
    act: int = Field(default=1, ge=1)
    location_prompt: str = Field(min_length=10)
    camera_angle: str = Field(min_length=3)
    shot_type: ShotType
    image_prompt: str = Field(
        min_length=20,
        description="Visual prompt containing all visible characters' immutable traits.",
    )
    motion_prompt: str = Field(
        min_length=0,
        description="Required for i2v; describe only 3-5 seconds of physically plausible motion.",
    )
    dialogue: list[DialogueLine] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_motion_prompt(self) -> "Scene":
        if self.shot_type == "i2v" and not self.motion_prompt.strip():
            raise ValueError("i2v scenes require a motion_prompt")
        return self


class MusicCue(StrictSchema):
    act: int = Field(ge=1)
    mood_tags: list[str] = Field(min_length=1, max_length=8)
    filename: str = Field(
        default="auto",
        description="Asset-relative BGM filename, or auto for a later mood match.",
    )
    volume_db: float = Field(default=-20.0, ge=-60.0, le=0.0)


class SfxCue(StrictSchema):
    scene_id: str
    after_dialogue_index: int = Field(
        ge=0,
        description="Insert SFX after this zero-based dialogue line, or 0 for before the first line.",
    )
    description: str = Field(min_length=2, max_length=200)
    filename: str = Field(
        default="auto",
        description="Asset-relative SFX filename, or auto for a later semantic match.",
    )
    volume_db: float = Field(default=-8.0, ge=-60.0, le=0.0)


class SubtitleStyle(StrictSchema):
    font: str = Field(default="Noto Sans Devanagari")
    font_size: int = Field(default=48, ge=18, le=96)
    primary_color: str = Field(default="&H00FFFFFF", pattern=r"^&H[0-9A-Fa-f]{8}$")
    outline_color: str = Field(default="&H00000000", pattern=r"^&H[0-9A-Fa-f]{8}$")
    outline_width: int = Field(default=3, ge=0, le=12)
    shadow_depth: int = Field(default=1, ge=0, le=8)
    margin_v: int = Field(default=65, ge=0, le=500)
    max_characters_per_line: int = Field(default=46, ge=20, le=100)
    position: Literal["bottom", "top"] = "bottom"


class AudioLayoutManifest(StrictSchema):
    music_cues: list[MusicCue] = Field(min_length=1)
    sfx_cues: list[SfxCue] = Field(default_factory=list)
    subtitles: SubtitleStyle = Field(default_factory=SubtitleStyle)


class PlannerMetadata(StrictSchema):
    title: str = Field(min_length=1, max_length=120)
    genre: str = Field(default="romantic drama")
    premise: str = Field(min_length=10)
    target_minutes: float = Field(default=30, ge=0.01, le=180)
    language: str = Field(default="hi")


class DramaPlan(StrictSchema):
    schema_version: Literal["1.0"] = "1.0"
    metadata: PlannerMetadata
    characters: list[Character] = Field(min_length=1, max_length=12)
    scenes: list[Scene] = Field(min_length=1)
    audio_layout: AudioLayoutManifest

    @model_validator(mode="after")
    def validate_cross_references(self) -> "DramaPlan":
        character_ids = [character.id for character in self.characters]
        if len(set(character_ids)) != len(character_ids):
            raise ValueError("character IDs must be unique")
        scene_ids = [scene.scene_id for scene in self.scenes]
        if len(set(scene_ids)) != len(scene_ids):
            raise ValueError("scene IDs must be unique")

        characters = set(character_ids)
        music_acts = [cue.act for cue in self.audio_layout.music_cues]
        scene_acts = {scene.act for scene in self.scenes}
        if scene_acts - set(music_acts):
            raise ValueError("every scene act must have a background music cue")
        if len(set(music_acts)) != len(music_acts):
            raise ValueError("music cue act numbers must be unique")
        for scene in self.scenes:
            for line in scene.dialogue:
                if line.character_id not in characters:
                    raise ValueError(
                        f"scene {scene.scene_id} references unknown character {line.character_id}"
                    )
        scenes_by_id = {scene.scene_id: scene for scene in self.scenes}
        for cue in self.audio_layout.sfx_cues:
            if cue.scene_id not in scenes_by_id:
                raise ValueError(f"SFX cue references unknown scene {cue.scene_id}")
            dialogue_count = len(scenes_by_id[cue.scene_id].dialogue)
            if cue.after_dialogue_index >= dialogue_count:
                raise ValueError(
                    f"SFX cue index is out of range for scene {cue.scene_id}"
                )
        return self


class PlannerRequest(StrictSchema):
    premise: str = Field(min_length=10)
    target_minutes: float = Field(default=30, ge=0.01, le=180)
    language: str = Field(default="hi", min_length=2, max_length=16)
    source_transcript: str | None = None
    rewrite_instructions: str = Field(default="", max_length=5000)

    @model_validator(mode="after")
    def validate_source_mode(self) -> "PlannerRequest":
        if self.source_transcript is not None and not self.source_transcript.strip():
            raise ValueError("source_transcript cannot be blank")
        return self


__all__ = [
    "AudioLayoutManifest",
    "Character",
    "DialogueLine",
    "DramaPlan",
    "MusicCue",
    "PlannerMetadata",
    "PlannerRequest",
    "Scene",
    "SfxCue",
    "ShotType",
    "SubtitleStyle",
    "VoiceEngine",
]

