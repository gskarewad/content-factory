---
name: content-factory-wiki
description: Maintain a code-derived, citation-backed wiki for this repository. Use when explaining architecture, ingesting repository knowledge, answering project questions, refreshing documentation, or checking wiki drift.
---

# Content Factory Wiki

Maintain `wiki/` as a persistent orientation layer for this repository. The
code and configuration are authoritative; wiki pages are synthesized,
cross-linked explanations that must remain honest as the implementation
changes.

This follows the persistent-wiki pattern described in Andrej Karpathy's
[LLM Wiki gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f):
knowledge should compound through an index, an append-only log, and
maintained pages rather than disappearing into chat history.

## Repository-specific contract

- Read `wiki/SCHEMA.md`, `wiki/index.md`, and the tail of `wiki/log.md` before
  changing wiki content.
- Treat tracked source files, tests, and configuration as immutable sources.
  Do not copy generated media, credentials, logs, jobs, or model artifacts into
  the wiki.
- Every factual claim must cite a repository path and line range, for example
  `pipeline/planner.py:50-96`.
- Preserve uncertainty. If code and documentation disagree, report the
  discrepancy and prefer the code until it is resolved.
- Use relative Markdown links between wiki pages. Add at least two useful
  outbound links to each new substantive page.
- Update `wiki/index.md` and append one dated entry to `wiki/log.md` for every
  ingest, refresh, query archive, or lint operation.
- Never silently delete history. Supersede stale material with a dated update
  and explain the reason in the log.

## Workflows

### Orient

Read the schema, index, recent log entries, and only then the cited source
files needed for the task. Start with the index to keep context bounded.

### Refresh

Inspect changed files with `git diff` or `git log`, update only affected pages,
verify every citation still points to the described behavior, then update the
index and log. A source/config change that invalidates a resumable or safety
contract must be called out explicitly.

### Query

Answer from the smallest relevant set of wiki pages, then inspect source files
for any claim that affects correctness. Cite both the wiki page and the source
when useful. Archive durable answers under `wiki/generated/queries/` only when
they add reusable project knowledge.

### Lint

Check that:

1. every generated page is listed in `wiki/index.md`;
2. every substantive page has valid relative links and at least two outbound
   links;
3. citations use existing tracked paths and plausible line ranges;
4. no page claims generated artifacts are source-of-truth;
5. the log is append-only and the index count is accurate.

Report failures; do not repair source code as part of a wiki lint.

## Page conventions

Use short, scannable pages. Prefer one page per stable concept:
architecture, workflow, reliability contract, configuration family, or
troubleshooting topic. Put volatile run output in ignored `data/` and `logs/`,
not in the wiki.

Frontmatter is optional for small pages but recommended for larger pages:

```yaml
---
title: Human-readable title
type: architecture | workflow | contract | query
updated: YYYY-MM-DD
sources:
  - path/to/file.py:10-20
---
```

