---
title: Telegram Copilot interface
type: architecture
updated: 2026-12-31
sources:
  - scripts/copilot_telegram_bot.py:650-790
  - scripts/copilot_telegram_bot.py:870-1035
  - scripts/telegram_pipeline_jobs.py:76-180
  - docs/telegram-copilot.md:40-108
  - Dockerfile:1-31
---

# Telegram Copilot interface

## Summary

The repository includes a private Telegram interface for the Copilot CLI. It
uses outbound long polling, restricts access to configured Telegram user IDs,
and runs as a user systemd service on the VM. The Docker image remains the
media-pipeline runtime; the Telegram service is a separate process and can
use the same repository when configured on the host.

## Session model

The bot keeps local chat metadata and history in its state file. `/sessions`
also synchronizes up to 100 remote Copilot sessions with
`copilot sessions list --remote`. Selecting a remote entry resumes it by task
ID using Copilot's native `--resume` option. Telegram requests a bounded
read-only preview of the latest two message pairs because the CLI does not
provide a direct transcript-read API; that preview request is itself recorded
in the resumed Copilot session.

Local and cloud sessions support selection, new chats, rename, pin, archive,
and persistent custom names. Cloud synchronization updates remote metadata
without replacing a user-defined custom name.

## Operations and safety

Copilot requests run asynchronously and expose cancellation status. Pipeline
jobs are tracked separately through manifests and support progress, approval,
retry, resume, output previews, and delivery. Media delivery is restricted to
configured roots and Telegram's upload limit.

The bot launches Copilot with `--allow-all`, so the Telegram account is a
privileged control surface. Keep the bot token private, restrict allowed user
IDs, and treat the host service as trusted administrative access. The Docker
image sets `/app` as the Python path and exposes a health check for the
application import; its default command remains the online pipeline.

## Source citations

- Bot configuration, state, cloud-session synchronization, resume commands,
  and bounded previews: `scripts/copilot_telegram_bot.py:650-790`
- Telegram callbacks, session controls, and command routing:
  `scripts/copilot_telegram_bot.py:870-1035`
- Pipeline job persistence and discovery: `scripts/telegram_pipeline_jobs.py:76-180`
- Setup, commands, cloud-session behavior, and security warning:
  `docs/telegram-copilot.md:40-108`
- Container runtime, media dependencies, Python path, and health check:
  `Dockerfile:1-31`

## Related pages

- [Architecture](architecture.md)
- [Workflows](workflows.md)
- [Reliability contracts](reliability-contracts.md)
- [Long-form story workflow](long-form-story.md)
