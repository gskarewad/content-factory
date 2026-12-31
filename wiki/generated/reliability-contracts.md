---
title: Reliability contracts
type: contract
updated: 2026-12-31
sources:
  - pipeline/planner.py:50-96
  - scripts/run_pipeline_offline.py:55-73
  - scripts/run_story_pipeline.py:78-117
  - .github/copilot-instructions.md:60-72
  - pipeline/production.py:77-125
  - pipeline/production.py:346-375
  - scripts/story_editor.py:1-124
---

# Reliability contracts

## Resumability is conditional

Existing artifacts may be reused only when their request or stage signature
matches the current inputs and options. A missing planner signature or a
different request is an explicit error unless the caller chooses `force=True`.
Offline stages apply the same principle and verify every expected output after
execution.

## State writes are durable

Job and checkpoint metadata is written through temporary sibling files followed
by replacement. Stage state records running, completed, skipped, or failed
outcomes rather than treating the presence of one output file as proof that a
stage succeeded.

## Contracts are validated at boundaries

The drama planner validates requests and plans with Pydantic. The story flow
validates stage inputs and refuses inconsistent deterministic jobs. Approval
gates are persisted so review is explicit and resumable.

## Rendering is not success

A command completing is insufficient: expected artifacts must exist and later
verification must check media properties. The repository conventions require
preserving FFmpeg/FFprobe checks and avoiding success-shaped fallbacks.

The drama production path additionally verifies every generated `i2v` clip
with FFmpeg frame hashes and rejects clips that have no visible frame change.
Generated dialogue that leaves more than 5% of the target duration to silence
is rejected instead of being padded into an apparently complete video.

## Configuration participates in cache identity

Drama audio manifests include the TTS configuration in their signature, and
each line sidecar records the selected speech speed. Changing Kokoro speed
therefore invalidates stale audio rather than silently reusing it.

## Editorial review does not mutate the story

The long-form story editor writes a signed review report containing findings,
continuity risks, and Marathi-language notes. The report becomes part of the
script approval artifacts, while the generated story and narration remain
unchanged until an explicit revision is made.

## Safety boundaries

Offline and online flows share legacy text artifacts, so forced reruns of those
shared stages are intentionally rejected. YouTube upload remains opt-in, and
the landscape upload precedes portrait Shorts.

## Source citations

- Planner request signatures and atomic writes:
  `pipeline/planner.py:50-96`
- Offline signatures, shared-stage protection, and output validation:
  `scripts/run_pipeline_offline.py:55-73`
- Story signatures, approvals, and persisted approval state:
  `scripts/run_story_pipeline.py:78-117`
- Audio signatures, speech-speed sidecars, and silence-gap rejection:
  `pipeline/production.py:77-125`
- I2V frame-motion verification:
  `pipeline/production.py:346-375`
- Signed editorial and Marathi review:
  `scripts/story_editor.py:56-96`
- Repository-wide reliability and media rules:
  `.github/copilot-instructions.md:60-72`

## Related pages

- [Architecture](architecture.md)
- [Workflows](workflows.md)
- [Drama production contract](drama-production.md)
- [Long-form story workflow](long-form-story.md)

