---
title: Drama production contract
type: contract
updated: 2026-12-31
sources:
  - main.py:22-45
  - pipeline/planner.py:126-209
  - pipeline/production.py:55-125
  - pipeline/production.py:224-375
  - pipeline/production.py:445-523
  - configs/config.yaml:18-27
  - configs/manual_contract_story.json:1-106
---

# Drama production contract

## Summary

The drama smoke pipeline now supports deterministic manual plans as well as
Gemini-generated plans. A production invocation may pass
`--script configs/manual_contract_story.json`; the JSON must validate as a
`DramaPlan` and its `metadata.target_minutes` must match `--seconds`.

## Short-video planning

For sub-minute requests, the planner targets 1.6-2.7 spoken words per second
and requires at least one `i2v` scene. If Gemini returns an invalid short plan,
the planner makes a repair request that preserves characters, scene order,
visual descriptions, and story facts while rewriting dialogue only.

The checked-in manual contract demonstrates the intended shape: immutable
character visual descriptions are repeated in image prompts, and the decisive
photograph scene supplies a non-empty motion prompt.

## Audio timing

Kokoro accepts `tts.kokoro.speech_speed`, currently configured as `0.67`.
The speed is included in audio sidecars and in the audio manifest signature,
so changing it invalidates cached audio. Production refuses to fill a gap
larger than 5% of the target duration with silence.

## Motion and rendering

After image generation, every planned `i2v` clip must exist and contain at
least two distinct FFmpeg frame hashes. The final manifest reports the
workspace, script, video, audio, and subtitle paths only after this validation
and rendering path completes.

## Source citations

- Manual script CLI option: `main.py:22-45`
- Short-plan repair and word-budget rules: `pipeline/planner.py:126-209`
- Kokoro speed, audio signatures, and sidecars:
  `pipeline/production.py:55-125`
- Silence-gap rejection and motion verification:
  `pipeline/production.py:224-375`
- Manual-plan loading, duration checks, and final validation:
  `pipeline/production.py:445-523`
- Configured speech speed: `configs/config.yaml:18-27`
- Example manual plan contract: `configs/manual_contract_story.json:1-106`

## Related pages

- [Architecture](architecture.md)
- [Workflows](workflows.md)
- [Reliability contracts](reliability-contracts.md)
