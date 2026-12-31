# Copilot instructions for `content-factory`

## Build, test, and run commands

The project targets Python 3.10 and requires FFmpeg/FFprobe for media work. The normal local setup creates `venv/`, installs the pinned dependencies, initializes runtime directories/database state, and creates `.env`:

```bash
./setup.sh
```

Run the complete CPU-testable suite with the repository virtual environment:

```bash
venv/bin/python -m unittest discover -s tests
```

Run one module or one test method:

```bash
venv/bin/python -m unittest tests.test_offline_config -v
venv/bin/python -m unittest tests.test_drama_planner.DramaPlannerTest.test_mock_plan_validates_and_checkpoints
```

There is no separate lint or build command configured in the repository. Docker builds the online runtime with:

```bash
docker compose build
docker compose run --rm pipeline python scripts/run_pipeline.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

Useful workflow entrypoints:

```bash
./run_pipeline.sh "https://www.youtube.com/watch?v=VIDEO_ID"       # online pipeline, backgrounded
./run_pipeline_offline.sh "https://www.youtube.com/watch?v=VIDEO_ID" # cached local TTS/images, backgrounded
./run_story_pipeline.sh "premise text"                             # story-first fiction flow
python main.py preview "premise text" --seconds 30                  # GPU-free drama smoke preview
```

Use `venv-offline/` for the offline pipeline and `venv-tts/` for its Parler-TTS stage after `./setup_offline.sh`. Offline inference sets Hugging Face offline environment variables and requires the configured NVIDIA GPU profile and cached models.

## Architecture

There are three related workflows:

- **Online source-video pipeline:** `scripts/run_pipeline.py` coordinates download, transcription, Marathi translation/refinement, Gemini TTS, story-image generation, landscape/portrait rendering, verification, and optional YouTube upload. Each stage writes artifacts under `input/` or `data/` and records status in `data/jobs/<id>.json`; existing valid outputs are skipped so rerunning the same URL resumes work.
- **Offline source-video pipeline:** `scripts/run_pipeline_offline.py` reuses the online download/transcription/text stages, then uses cached local TTS and image models, scene prompts, multi-scene rendering, and verification. `scripts/offline_config.py` merges `config/settings.json` with offline defaults. The offline job uses a `VIDEO_ID-offline` work ID, a GPU lock, and stage signatures; do not run online and offline flows concurrently for the same source.
- **Story-first fiction pipeline:** `scripts/run_story_pipeline.py` starts from a premise and runs deterministic, approval-gated stages for script, story bible, character references, local Marathi narration, Hindi subtitles, scene prompts/images, optional capped LTX hero clips, render/verification, trailer, and thumbnail. Review `data/stories/<id>/` artifacts and pass `--approve script` and `--approve references` at the explicit gates. `--dry-run` does not call models or create a job.

The newer drama smoke pipeline is separate from those source-video workflows. `main.py` dispatches `preview` to `pipeline.preview.run_mock_preview` or `production` to `pipeline.production.run_production`. `pipeline.planner.GeminiPlanner` creates a validated `DramaPlan` from `configs/config.yaml`, checkpoints it with a request signature, and supports mock or Gemini production mode. `pipeline.production` then synthesizes per-line audio, generates scene images/motion, writes subtitle timing from the audio manifest, and renders/verifies the final video. `pipeline.schemas` is the shared Pydantic contract and enforces character/scene IDs, voice references, i2v motion prompts, and cross-stage references.

The main configuration families are intentionally distinct:

- `config/settings.json` controls the established online/offline/story workflows, model rotation, output formats, GPU profile, and YouTube behavior.
- `configs/config.yaml` controls the drama planner/smoke pipeline.
- `config/*requirements*.txt` contains pinned or workflow-specific dependency sets.

Generated media, models, jobs, logs, and local inputs are ignored by Git. Source changes should normally be made in `pipeline/`, `scripts/`, `tests/`, configuration files, or documentation rather than generated `data/`/`output/` artifacts.

## Repository-specific conventions

- Tests use the standard library `unittest` framework, not pytest. Keep tests runnable without GPU/model downloads by mocking external model clients and subprocess-heavy stages where appropriate.
- Stage orchestration is resumable and idempotent. Preserve existing job manifests, stage signatures, request signatures, approval markers, progress files, and output sidecars when changing a stage. A changed input/config should invalidate the relevant artifact rather than silently reusing it.
- File writes for manifests/checkpoints commonly use a sibling `.tmp` file followed by replacement. Follow that pattern for job state and other resumable metadata.
- Cross-stage data is passed through explicit JSON/text/WAV artifacts and manifests. When adding a stage, update both its expected outputs and the job/stage bookkeeping so a successful command cannot be reported complete with missing artifacts.
- The established pipeline invokes scripts from the repository root and passes the selected interpreter explicitly. Preserve `cwd=ROOT`, the configured per-stage interpreter, and the propagated `PATH`/environment behavior when changing orchestration.
- Online model sets `0`, `1`, and `2` are assigned under a file lock for new jobs and saved on the job for resumes. Do not select a different model set during resume; existing TTS progress must remain compatible with the saved models.
- The offline flow shares transcription, translation, and refinement artifacts with the online flow. Forced reruns of those shared legacy stages are intentionally rejected to avoid overwriting shared outputs.
- Story and drama schemas are validated at boundaries. Preserve Pydantic validation and explicit errors for unknown character references, duplicate IDs, invalid voice references, missing i2v motion prompts, and invalid SFX/music references.
- Character visual descriptions in drama/story prompts are intended to remain deterministic across scene images; when visible characters are added to a prompt, include their full immutable visual description rather than only their names.
- Media rendering and verification depend on FFmpeg/FFprobe and use explicit codec, pixel-format, resolution, duration, and subtitle settings from configuration. Keep verification after rendering and do not replace failures with success-shaped fallbacks.
- YouTube upload is opt-in (`youtube.auto_upload` is false by default). Preserve channel checks, privacy/scheduling settings, dry-run behavior, and the requirement that the landscape video is uploaded before portrait Shorts.
