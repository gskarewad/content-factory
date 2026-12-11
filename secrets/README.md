# Secrets Directory

This directory holds machine-local OAuth credentials and is excluded from Git.

To enable YouTube uploads on a new machine:

1. Download your Google Cloud OAuth 2.0 Desktop App client secret JSON and save it as:
   `secrets/youtube-client-secret.json`
2. Authorize your target YouTube channel:
   ```bash
   ./venv/bin/python scripts/youtube_auth.py
   ```
   This generates `secrets/youtube-token.json` locally.
3. Verify the authorized channel:
   ```bash
   ./venv/bin/python scripts/youtube_auth.py --check
   ```
