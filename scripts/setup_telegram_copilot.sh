#!/usr/bin/env bash
set -euo pipefail

config_dir="${XDG_CONFIG_HOME:-$HOME/.config}"
config_file="$config_dir/copilot-telegram.env"
repository="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "Private setup for the Telegram-to-Copilot bot."
echo "The token is read without echo and is not stored in this repository."
echo

read -r -s -p "BotFather token: " bot_token
echo
if [[ -z "$bot_token" ]]; then
  echo "A bot token is required." >&2
  exit 1
fi

read -r -p "Your numeric Telegram user ID (leave blank to start /id discovery): " user_id
user_id="${user_id//[[:space:]]/}"
if [[ -n "$user_id" && ! "$user_id" =~ ^[0-9]+$ ]]; then
  echo "The Telegram user ID must contain digits only." >&2
  exit 1
fi

bootstrap=0
if [[ -z "$user_id" ]]; then
  bootstrap=1
fi

mkdir -p "$config_dir"
umask 077
temporary="$(mktemp "$config_file.tmp.XXXXXX")"
trap 'rm -f "$temporary"' EXIT
cat >"$temporary" <<EOF
TELEGRAM_BOT_TOKEN=$bot_token
TELEGRAM_ALLOWED_USER_IDS=$user_id
TELEGRAM_BOOTSTRAP_ID_DISCOVERY=$bootstrap
COPILOT_REPOSITORY=$repository
COPILOT_TELEGRAM_MEDIA_ROOTS=$repository
COPILOT_TELEGRAM_TIMEOUT_SECONDS=1800
EOF
mv "$temporary" "$config_file"
chmod 600 "$config_file"
trap - EXIT

systemctl --user daemon-reload
systemctl --user enable --now copilot-telegram.service
systemctl --user status copilot-telegram.service --no-pager

if [[ "$bootstrap" == 1 ]]; then
  echo
  echo "ID discovery is active. Send /id to your Telegram bot."
  echo "Then rerun this script, enter the returned numeric ID, and it will lock the bot."
else
  echo
  echo "Telegram bot is active for user ID $user_id."
  echo "Send /help in Telegram to test it."
fi
