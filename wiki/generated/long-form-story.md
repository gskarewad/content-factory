---
title: Long-form story workflow
type: workflow
updated: 2026-12-31
sources:
  - scripts/story_script.py:20-82
  - scripts/story_script.py:140-204
  - scripts/story_editor.py:1-124
  - scripts/run_story_pipeline.py:19-224
---

# Long-form story workflow

## Summary

The story-first pipeline is the repository's long-form character-video path.
It accepts a premise and a target duration from 30 through 60 minutes, writes
Marathi narration plus Hindi subtitle text, and produces a visual bible,
character references, scene prompts, narration, render, trailer, and
thumbnail.

## Story development

The generator now asks for a character-driven drama with a protagonist want,
causal escalation, character arcs, setup/payoff, and a satisfying ending before
chapter drafting. It produces 10–24 chapters and validates Marathi length
between 110 and 170 words per minute.

## Editorial gate

After the script is generated, `story_editor.py` performs a non-destructive
editorial and Marathi-language review. The report checks structure, pacing,
continuity, character arcs, visual filmability, and natural spoken Marathi.
The report is included in the existing script approval gate; it never silently
rewrites the approved story.

## Production handoff

Once the script and editorial report are approved, the existing pipeline
extracts a story bible, generates reusable character references, creates
scene prompts from the narration timeline, synthesizes Marathi narration,
creates Hindi subtitles, renders the landscape video, and verifies outputs.
Every stage remains signature-based and resumable.

## Source citations

- 30–60 minute bounds and word-count validation:
  `scripts/story_script.py:20-82`
- Long-form character-drama prompt and chapter generation:
  `scripts/story_script.py:140-204`
- Editorial and Marathi review contract:
  `scripts/story_editor.py:1-124`
- Review stage, approval gate, and downstream production:
  `scripts/run_story_pipeline.py:19-224`

## Related pages

- [Architecture](architecture.md)
- [Workflows](workflows.md)
- [Reliability contracts](reliability-contracts.md)
- [Drama production contract](drama-production.md)
