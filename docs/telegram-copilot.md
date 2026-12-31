# Telegram interface for GitHub Copilot

The bot runs on the VM and connects to Telegram with outbound HTTPS long polling.
It does not require an inbound GCP firewall rule or a public web server.

## One-time setup

1. Use Telegram BotFather to create a bot and copy its token.
2. Find your numeric Telegram user ID.
3. Create the private VM environment file:

```bash
cp ~/.config/copilot-telegram.env.example ~/.config/copilot-telegram.env
chmod 600 ~/.config/copilot-telegram.env
nano ~/.config/copilot-telegram.env
```

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_IDS`. Do not commit or paste
the bot token into source code.

If you do not yet know the numeric ID:

1. Set `TELEGRAM_ALLOWED_USER_IDS=` to an empty value.
2. Set `TELEGRAM_BOOTSTRAP_ID_DISCOVERY=1`.
3. Start the service, send `/id` to the bot, then immediately turn discovery off.
4. Put the returned ID in `TELEGRAM_ALLOWED_USER_IDS` and restart.

Bootstrap mode ignores every command except `/id` and cannot invoke Copilot.

4. Start the service:

```bash
systemctl --user daemon-reload
systemctl --user enable --now copilot-telegram.service
loginctl enable-linger "$USER"
systemctl --user status copilot-telegram.service --no-pager
journalctl --user -u copilot-telegram.service -f
```

## Phone commands

- Send text to ask Copilot to inspect or modify the configured repository.
- Send a photo, document, audio, or video to provide it to Copilot as an attachment.
- `/new` starts a fresh Copilot conversation.
- `/rename <name>` renames the active chat.
- `/status` prints the repository and persistent Copilot session ID.
- `/sessions` shows clickable saved chats and a New Chat button.
- `/cloud-sessions` refreshes the list from Copilot's synced cloud sessions.
- Selecting a chat shows up to six recent messages and the session buttons use
  the latest prompt as a short preview.
- Cloud sessions can be selected and resumed with Copilot's native resume
  mechanism. Telegram requests a bounded read-only transcript preview showing
  the latest two message pairs before continuing the conversation.
- Chat controls support rename, pin, archive, and a persistent bottom keyboard.
- Copilot requests run asynchronously with a live status and Cancel button.
- `/files` provides paginated image/video/audio filters and clickable previews.
- `/find <query>` searches generated file names and directories.
- `/send path/to/file` sends a generated file to the phone.
- `/pipeline` opens online, offline, and character/story flow selection.
- `/online <YouTube URL>` starts the online flow directly.
- `/offline <YouTube URL>` starts the offline flow directly.
- `/character <premise>` starts the character/story flow directly.
- `/progress` scans all repository jobs and shows clickable newest-first runs,
  including jobs started outside Telegram, with their current status.
- Progress cards show percentage, elapsed time, ETA, retry/resume, and are
  edited in place as stages change. Completed outputs are previewed and sent.
- `/template` saves per-flow defaults such as duration, formats, or hero clips.
- `/speak <text>` creates an optional Ogg/Opus voice reply with local TTS.
- Voice notes sent to the bot are transcribed and answered by Copilot.
- Pipeline approval cards preview scripts/references and support Request
  changes as well as Approve.
- `/help` prints the command list.

Cloud session listing uses `copilot sessions list --remote` and supports up to
100 sessions. A cloud preview invokes `copilot --resume=<task-id>` with a
read-only instruction that forbids tools and file changes. The preview request
is still recorded by Copilot as part of the resumed session because the CLI
does not currently expose a transcript-read API; if preview generation fails,
the session remains selectable and the next Telegram message can still resume
it.

When Copilot should return a generated file automatically, the bot recognizes
lines in this exact form:

```text
TELEGRAM_FILE: output/example.mp4
```

Only the configured Telegram user IDs may use the bot. File delivery is limited
to paths in `COPILOT_TELEGRAM_MEDIA_ROOTS` and Telegram's 50 MiB bot upload
limit.

Only one pipeline runs at a time to avoid GPU and shared-artifact conflicts.
Online and offline flows require a YouTube URL. The character/story flow is
premise-based and supports the repository's script and reference approval
gates directly from Telegram.

## Useful administration commands

```bash
systemctl --user restart copilot-telegram.service
systemctl --user stop copilot-telegram.service
systemctl --user disable copilot-telegram.service
```

The bot runs Copilot with `--allow-all`, so possession of the bot conversation
grants full configured machine permissions. Keep the bot token private and the
allowed-user list restricted to your own numeric Telegram ID.
