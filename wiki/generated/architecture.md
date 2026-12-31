---
title: Content Factory architecture
type: architecture
updated: 2026-12-31
sources:
  - .github/copilot-instructions.md:42-58
  - main.py:14-45
  - pipeline/planner.py:50-96
  - pipeline/production.py:445-523
---

# Architecture

## Summary

Content Factory contains four related media workflows rather than one
monolithic pipeline:

1. the online source-video flow;
2. the offline source-video flow;
3. the story-first fiction flow; and
4. the newer drama planner/production flow.

The first three are orchestrated primarily from `scripts/`; the drama flow is
entered through `main.py` and uses the shared contracts in `pipeline/`.

## Boundaries

The established workflows use `config/settings.json`, while the drama
workflow uses `configs/config.yaml`. This separation is intentional: changing
the drama configuration does not implicitly change model rotation, YouTube
behavior, or the established source-video jobs.

The drama CLI selects a GPU-free preview or real production runner based on
the subcommand. Production can generate a plan with Gemini or load a
validated manual `DramaPlan` JSON, then checks its target duration and short
video constraints before rendering.

## Data shape

Stages communicate through explicit JSON, text, WAV, image, video, and
manifest artifacts. Job manifests under `data/jobs/` or story directories
record stage status and output locations; generated media is an output, not
the source of truth for design decisions.

## Source citations

- Workflow inventory and configuration split:
  `.github/copilot-instructions.md:42-58`
- CLI dispatch and arguments: `main.py:14-45`
- Planner validation, cache checks, and atomic checkpoint writes:
  `pipeline/planner.py:50-96`
- Production plan selection, validation, and output manifest:
  `pipeline/production.py:445-523`

## Related pages

- [Workflows](workflows.md)
- [Reliability contracts](reliability-contracts.md)
- [Drama production contract](drama-production.md)

