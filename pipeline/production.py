"""Production smoke/full-run orchestration for a validated drama plan."""

from __future__ import annotations

import gc
import hashlib
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import soundfile as sf
import yaml

from pipeline.planner import GeminiPlanner
from pipeline.schemas import DramaPlan, PlannerRequest, Scene
from pipeline.tts import KokoroTTS, Qwen3TTS, TTSEngine


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _run(command: list[object]) -> None:
    subprocess.run([str(value) for value in command], cwd=ROOT, check=True)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _srt_time(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    secs, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{milliseconds:03d}"


def _duration(path: Path) -> float:
    with sf.SoundFile(path) as audio:
        return float(len(audio) / audio.samplerate)


def _make_engine(engine_name: str, config: dict, language: str) -> TTSEngine:
    tts_config = config["tts"][engine_name]
    if engine_name == "kokoro":
        return KokoroTTS(
            language=language,
            sample_rate=int(tts_config["sample_rate"]),
            speech_speed=float(tts_config.get("speech_speed", 1.0)),
        )
    if engine_name == "qwen3_tts":
        return Qwen3TTS(
            model_name=str(tts_config["model"]),
            sample_rate=int(tts_config["sample_rate"]),
        )
    raise ValueError(f"Unsupported TTS engine: {engine_name}")


def generate_audio(
    plan: DramaPlan,
    project: Path,
    config: dict,
) -> tuple[Path, dict]:
    audio_dir = project / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = audio_dir / "manifest.json"
    signature = hashlib.sha256(
        (
            plan.model_dump_json()
            + json.dumps(config.get("tts", {}), sort_keys=True)
        ).encode("utf-8")
    ).hexdigest()
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("script_signature") == signature:
            full = audio_dir / "dialogue.wav"
            if full.is_file() and full.stat().st_size:
                return full, manifest

    characters = {character.id: character for character in plan.characters}
    line_records = []
    grouped: dict[str, list[tuple[Scene, int, object]]] = {}
    for scene in plan.scenes:
        for line_index, line in enumerate(scene.dialogue):
            character = characters[line.character_id]
            grouped.setdefault(character.voice_engine, []).append(
                (scene, line_index, line)
            )

    for engine_name, entries in grouped.items():
        engine = _make_engine(engine_name, config, plan.metadata.language)
        try:
            for scene, line_index, line in entries:
                character = characters[line.character_id]
                output = audio_dir / f"{scene.scene_id}-line-{line_index + 1:03d}.wav"
                sidecar = output.with_suffix(".json")
                line_signature = {
                    "text": line.text,
                    "emotion": line.emotion,
                    "voice": character.voice_id_or_ref_wav,
                    "engine": engine_name,
                    "speech_speed": config["tts"][engine_name].get("speech_speed", 1.0),
                }
                valid = False
                if output.is_file() and sidecar.is_file():
                    data = json.loads(sidecar.read_text(encoding="utf-8"))
                    valid = data.get("line_signature") == line_signature
                if not valid:
                    duration = engine.synthesize(
                        line.text,
                        character.voice_id_or_ref_wav,
                        output,
                    )
                    _write_json(
                        sidecar,
                        {
                            "line_signature": line_signature,
                            "duration_seconds": duration,
                        },
                    )
                line_records.append(
                    {
                        "scene_id": scene.scene_id,
                        "line_index": line_index,
                        "character_id": line.character_id,
                        "text": line.text,
                        "pause_ms": line.pause_ms,
                        "file": str(output),
                        "duration_seconds": _duration(output),
                    }
                )
        finally:
            engine.close()

    order = {
        (scene.scene_id, line_index): position
        for position, (scene, line_index) in enumerate(
            (scene, line_index)
            for scene in plan.scenes
            for line_index in range(len(scene.dialogue))
        )
    }
    line_records.sort(key=lambda item: order[(item["scene_id"], item["line_index"])])

    sample_rate = 24000
    full_samples: list[np.ndarray] = []
    timeline = 0.0
    scene_timings = []
    subtitle_items = []
    for scene_index, scene in enumerate(plan.scenes):
        scene_start = timeline
        for line in [item for item in line_records if item["scene_id"] == scene.scene_id]:
            samples, rate = sf.read(line["file"], dtype="float32")
            if rate != sample_rate:
                raise RuntimeError(
                    f"Unexpected TTS sample rate {rate}; expected {sample_rate}"
                )
            samples = np.asarray(samples, dtype=np.float32).reshape(-1)
            start = timeline
            timeline += len(samples) / sample_rate
            full_samples.append(samples)
            subtitle_items.append(
                {
                    "start": start,
                    "end": timeline,
                    "text": line["text"],
                    "character_id": line["character_id"],
                }
            )
            line["start"] = start
            line["end"] = timeline
            pause = round(sample_rate * line["pause_ms"] / 1000)
            if pause:
                full_samples.append(np.zeros(pause, dtype=np.float32))
                timeline += pause / sample_rate
        scene_timings.append(
            {
                "scene_id": scene.scene_id,
                "start": scene_start,
                "end": timeline,
            }
        )

    full = np.concatenate(full_samples) if full_samples else np.array([], dtype=np.float32)
    if not len(full):
        raise RuntimeError("Dialogue synthesis produced no audio")
    output = audio_dir / "dialogue.wav"
    sf.write(output, full, sample_rate, subtype="PCM_16")
    manifest = {
        "script_signature": signature,
        "sample_rate": sample_rate,
        "total_seconds": timeline,
        "lines": line_records,
        "scenes": scene_timings,
        "subtitles": subtitle_items,
    }
    _write_json(manifest_path, manifest)
    return output, manifest


def fit_audio_to_target(
    audio_path: Path,
    manifest: dict,
    target_seconds: int,
    output_dir: Path,
) -> tuple[Path, dict]:
    """Pad a short drama to its exact target, or fail rather than cut spoken dialogue."""
    duration = float(manifest["total_seconds"])
    if duration > target_seconds:
        raise RuntimeError(
            f"Generated dialogue is {duration:.1f}s, longer than the {target_seconds}s target"
        )
    if abs(duration - target_seconds) < 0.01:
        return audio_path, manifest
    if target_seconds - duration > max(1.5, target_seconds * 0.05):
        raise RuntimeError(
            f"Generated dialogue is only {duration:.1f}s for a {target_seconds}s video; "
            "refusing to fill the gap with more than 5% silence"
        )
    samples, rate = sf.read(audio_path, dtype="float32")
    padding = round((target_seconds - duration) * rate)
    fitted = np.concatenate([np.asarray(samples, dtype=np.float32).reshape(-1),
                             np.zeros(padding, dtype=np.float32)])
    sf.write(audio_path, fitted, rate, subtype="PCM_16")
    updated = dict(manifest)
    updated["content_seconds"] = duration
    updated["tail_padding_seconds"] = target_seconds - duration
    updated["total_seconds"] = float(target_seconds)
    if updated.get("scenes"):
        updated["scenes"][-1]["end"] = float(target_seconds)
    _write_json(output_dir / "audio" / "manifest.json", updated)
    return audio_path, updated


def generate_images(
    plan: DramaPlan,
    project: Path,
    config: dict,
) -> dict:
    from scripts.local_image import LocalImageGenerator
    from scripts.offline_config import load_offline
    from scripts.gpu import stage_main_guard

    images_dir = project / "images" / "scenes" / "landscape"
    images_dir.mkdir(parents=True, exist_ok=True)
    offline = load_offline({})
    image_cfg = offline["images"]
    settings_images = config["visuals"]
    image_cfg.update(
        width=int(settings_images["width"]),
        height=int(settings_images["height"]),
        dtype="float16",
        cpu_offload=True,
    )
    image_cfg["sizes"]["landscape"] = [1024, 576]
    image_cfg["seed"] = 12345
    generator = None
    manifest = {"images": []}
    characters = {character.id: character.visual_description for character in plan.characters}
    try:
        with stage_main_guard(min(12, int(settings_images["max_vram_gb"]))):
            for index, scene in enumerate(plan.scenes):
                output = images_dir / f"scene-{index + 1:04d}.png"
                visible = sorted({
                    line.character_id for line in scene.dialogue
                })
                prompt = " ".join([
                    scene.image_prompt,
                    *(characters[character_id] for character_id in visible),
                    "Cinematic realistic drama, natural anatomy, no text or watermark.",
                ])
                seed = 12345 + index
                signature = {
                    "prompt": prompt,
                    "seed": seed,
                    "size": image_cfg["sizes"]["landscape"],
                    "model": image_cfg["model"],
                }
                sidecar = output.with_suffix(".json")
                valid = False
                if output.is_file() and output.stat().st_size and sidecar.is_file():
                    valid = json.loads(sidecar.read_text(encoding="utf-8")) == signature
                if not valid:
                    generator = generator or LocalImageGenerator(image_cfg)
                    generator.generate_to(
                        prompt,
                        tuple(image_cfg["sizes"]["landscape"]),
                        seed,
                        output,
                    )
                    _write_json(sidecar, signature)
                manifest["images"].append(
                    {"scene_id": scene.scene_id, "index": index, "file": str(output)}
                )
    finally:
        if generator is not None:
            generator.close()
        gc.collect()
    _write_json(project / "images" / "manifest.json", manifest)
    return manifest


def generate_motion_clips(
    plan: DramaPlan,
    project: Path,
    config: dict,
) -> Path:
    from scripts.hero_video import generate_heroes
    scenes = [
        {
            "index": index,
            "prompt": scene.motion_prompt or scene.image_prompt,
            "hero": scene.shot_type == "i2v",
        }
        for index, scene in enumerate(plan.scenes)
    ]
    image_dir = project / "images" / "scenes" / "landscape"
    output_dir = project / "clips"
    ltx = config["visuals"]
    generate_heroes(
        scenes,
        image_dir,
        output_dir,
        {
            "seed": 12345,
            "width": 512,
            "height": 320,
            "frames": int(ltx["i2v_frames"]),
            "fps": int(ltx["i2v_fps"]),
            "steps": int(ltx["i2v_steps"]),
        },
        maximum=8,
    )
    return output_dir


def verify_motion_clips(plan: DramaPlan, motion_dir: Path) -> None:
    i2v_scenes = [
        (index, scene)
        for index, scene in enumerate(plan.scenes)
        if scene.shot_type == "i2v"
    ]
    for index, scene in i2v_scenes:
        path = motion_dir / f"scene-{index + 1:04d}.mp4"
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f"I2V scene {scene.scene_id} did not produce a motion clip")
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
                "-map", "0:v:0", "-f", "framemd5", "-",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        hashes = {
            line.rsplit(",", 1)[-1].strip()
            for line in result.stdout.splitlines()
            if line and not line.startswith("#")
        }
        if len(hashes) < 2:
            raise RuntimeError(f"I2V scene {scene.scene_id} generated no visible frame motion")


def render_video(
    plan: DramaPlan,
    project: Path,
    audio_path: Path,
    audio_manifest: dict,
    motion_dir: Path,
    config: dict,
) -> Path:
    from scripts.offline_config import load_offline
    from scripts.render_offline import render_range

    timings = {item["scene_id"]: item for item in audio_manifest["scenes"]}
    scenes = []
    for index, scene in enumerate(plan.scenes):
        timing = timings[scene.scene_id]
        scenes.append(
            {
                "index": index,
                "start": float(timing["start"]),
                "end": float(timing["end"]),
                "prompt": scene.image_prompt,
            }
        )
    render_cfg = load_offline({})["render"]
    render_cfg.update(
        fps=int(config["assembly"]["fps"]),
        workers=1,
        transition="cut",
        transition_seconds=0,
        encoder=str(config["assembly"]["video_codec"]),
    )
    raw = project / "assembled-raw.mp4"
    render_range(
        scenes,
        audio_path,
        project / "images" / "scenes" / "landscape",
        raw,
        [int(config["assembly"]["width"]), int(config["assembly"]["height"])],
        render_cfg,
        False,
        motion_dir=motion_dir,
    )

    subtitle_path = project / "subtitles.srt"
    blocks = []
    for index, item in enumerate(audio_manifest["subtitles"], 1):
        blocks.append(
            f"{index}\n{_srt_time(item['start'])} --> {_srt_time(item['end'])}\n"
            f"{item['character_id']}: {item['text']}"
        )
    subtitle_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    final = project / "final.mp4"
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", raw,
        "-vf", f"subtitles={subtitle_path}",
        "-c:v", str(config["assembly"]["video_codec"]),
        "-preset", "medium", "-crf", "20",
        "-pix_fmt", str(config["assembly"]["pixel_format"]),
        "-c:a", str(config["assembly"]["audio_codec"]),
        "-b:a", "192k", "-movflags", "+faststart", final,
    ])
    return final


def run_production(
    premise: str,
    seconds: int = 30,
    config_path: Path = ROOT / "configs" / "config.yaml",
    output_root: Path | None = None,
    script_path: Path | None = None,
) -> dict:
    maximum_seconds = 300 if script_path is not None else 90
    if not 10 <= seconds <= maximum_seconds:
        raise ValueError(
            f"Production duration must be between 10 and {maximum_seconds} seconds"
        )
    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    if config.get("mode") != "production":
        raise ValueError("Set mode: production in config.yaml for a real run")
    request = PlannerRequest(
        premise=premise,
        target_minutes=seconds / 60,
        language=str(config["project"]["language"]),
        rewrite_instructions=(
            "Use Kokoro for every character. The output is a 30-second benchmark, so write only "
            "one or two concise scenes with a complete hook and reveal."
        ),
    )
    digest = hashlib.sha256(request.model_dump_json().encode()).hexdigest()[:12]
    project = (Path(output_root or config["project"]["workspace_root"]) / f"prod-{digest}")
    project.mkdir(parents=True, exist_ok=True)
    project_script_path = project / "script.json"
    if script_path is None:
        planner = GeminiPlanner(config)
        plan = planner.plan(request, project_script_path)
    else:
        source_script = Path(script_path)
        if not source_script.is_file():
            raise FileNotFoundError(f"Manual script not found: {source_script}")
        plan = DramaPlan.model_validate_json(source_script.read_text(encoding="utf-8"))
        if abs(float(plan.metadata.target_minutes) * 60 - seconds) > 0.01:
            raise ValueError(
                f"Manual script target_minutes ({plan.metadata.target_minutes}) "
                f"does not match --seconds ({seconds})"
            )
        project_script_path.write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    minimum_words = round(seconds * 1.6)
    maximum_words = round(seconds * 2.7)
    word_count = sum(
        len(line.text.split())
        for scene in plan.scenes
        for line in scene.dialogue
    )
    if (script_path is None and
            (not minimum_words <= word_count <= maximum_words
             or not any(scene.shot_type == "i2v" for scene in plan.scenes))):
        if script_path is not None:
            raise ValueError(
                f"Manual script must contain {minimum_words}-{maximum_words} dialogue words "
                "and at least one i2v scene"
            )
        plan = planner.plan(request, project_script_path, force=True)
    unsupported = [
        character.voice_id_or_ref_wav
        for character in plan.characters
        if character.voice_engine != "kokoro"
    ]
    if unsupported:
        raise RuntimeError(
            "This production smoke requires Kokoro voices only; install/reference Qwen3 voices for clone mode"
        )
    audio, audio_manifest = generate_audio(plan, project, config)
    audio, audio_manifest = fit_audio_to_target(
        audio, audio_manifest, seconds, project
    )
    generate_images(plan, project, config)
    motion_dir = generate_motion_clips(plan, project, config)
    verify_motion_clips(plan, motion_dir)
    final = render_video(plan, project, audio, audio_manifest, motion_dir, config)
    manifest = {
        "workspace": str(project.resolve()),
        "script": str(project_script_path.resolve()),
        "video": str(final.resolve()),
        "audio": str(audio.resolve()),
        "subtitles": str((project / "subtitles.srt").resolve()),
        "duration_seconds": _duration(audio),
    }
    _write_json(project / "production-manifest.json", manifest)
    return manifest

