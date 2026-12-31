# Content Factory Wiki Schema

## Purpose

This wiki explains how the repository turns source video or a story premise
into verified Marathi media. It is an orientation layer, not a replacement for
the implementation.

## Source of truth

Tracked Python, shell, YAML, JSON, test, and documentation files are the
authoritative sources. Wiki pages may summarize them but must cite exact paths
and line ranges. Generated files under `data/`, `output/`, `logs/`, local
virtual environments, model caches, and credentials are not wiki sources.

## Layout

```text
wiki/
├── SCHEMA.md
├── index.md
├── log.md
├── raw/                 # Optional human-curated external references
└── generated/           # Agent-maintained, citation-backed pages
    ├── architecture.md
    ├── workflows.md
    └── reliability-contracts.md
```

## Editing rules

- Read `SCHEMA.md`, `index.md`, and recent `log.md` entries before editing.
- Keep pages focused and link related concepts with relative Markdown links.
- Cite implementation claims as `path:start-end`.
- Do not invent behavior from names or stale documentation.
- When behavior changes, refresh affected pages in the same change when
  practical; otherwise log the known drift.
- Keep `log.md` append-only.

## Required page sections

Architecture and workflow pages should include:

1. **Summary**
2. **Flow or invariants**
3. **Source citations**
4. **Related pages**

