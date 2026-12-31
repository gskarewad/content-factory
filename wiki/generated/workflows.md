---
title: Pipeline workflows
type: workflow
updated: 2026-12-31
sources:
  - scripts/run_pipeline.py:25-138
  - scripts/run_pipeline_offline.py:18-71
  - scripts/run_story_pipeline.py:21-124
  - main.py:14-45
  - pipeline/production.py:445-523
  - scripts/story_editor.py:1-124
---

# Workflows

## Online source-video

`scripts/run_pipeline.py` downloads audio, runs the shared text stages, then
continues through narration, images, rendering, verification, and optional
upload. It records stage state in a job manifest and skips valid existing
outputs when resuming.

New jobs select model set `0`, `1`, or `2` under a file lock. A resumed job
keeps its saved selection so existing TTS progress remains compatible.

## Offline source-video

`scripts/run_pipeline_offline.py` reuses the online download, transcription,
translation, and refinement artifacts, then runs cached local TTS and image
stages. It computes stage signatures and rejects forced reruns of shared
legacy stages. Offline model execution sets Hugging Face offline environment
variables and uses a separate `VIDEO_ID-offline` work identity.

## Story-first fiction

`scripts/run_story_pipeline.py` derives a deterministic story identifier from
the premise and target duration. It accepts 30–60 minutes, generates
10–24 chapters, runs a non-destructive structural/continuity/Marathi editorial
review, and pauses at explicit `script` and `references` approval gates. It
then produces narration, subtitles, scene artifacts, optional capped hero
clips, the main render, trailer, and thumbnail. `--dry-run` returns the
planned stages and paths without creating a job or calling models.

## Drama preview and production

`main.py preview` calls the GPU-free mock runner. `main.py production` either
plans from the premise with Gemini or accepts an existing plan JSON through
`--script`. The production path requires a 10-90 second duration, validates
the manual plan's target duration, checks the short-video dialogue budget and
requires at least one `i2v` scene before audio, visuals, subtitles, and
rendering.

## Source citations

- Online job state, model rotation, subprocess environment, and stage status:
  `scripts/run_pipeline.py:25-138`
- Offline stage ordering, signatures, shared-stage protection, and output
  checks: `scripts/run_pipeline_offline.py:18-71`
- Story stage order, deterministic jobs, approvals, and dry-run behavior:
  `scripts/run_story_pipeline.py:21-124`
- Drama CLI dispatch: `main.py:14-45`
- Drama production plan input and validation: `pipeline/production.py:445-523`
- Long-form story/editorial stage: `scripts/story_script.py:20-204`,
  `scripts/story_editor.py:1-124`, `scripts/run_story_pipeline.py:19-224`

## Related pages

- [Architecture](architecture.md)
- [Reliability contracts](reliability-contracts.md)
- [Drama production contract](drama-production.md)
- [Long-form story workflow](long-form-story.md)

