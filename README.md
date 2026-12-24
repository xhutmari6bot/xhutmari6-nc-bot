# XHUTMARI6BOT — Telegram NC Bot

Telegram bot `@XHUTMARI6BOT`, deployed on Render as a free Web Service (Singapore).

## Features

- Menu: `.ALLstop`, `.delay <1-20>`, `.nc`, `.ncall`, `.live`, `.status`, `.groups`
- Command prefixes: `•`, `.`, `/`
- Auto group detection + saved GC names/IDs
- State (delay / NC / known groups) backed up to a pinned DM message and restored on restart
- Webhook mode (Render free friendly), health check at `/`

## Env vars (Render)

| Key | Value |
| --- | --- |
| `BOT_TOKEN` | Telegram bot token (secret) |
| `OWNER_ID` | Bot owner's Telegram numeric ID |
| `PYTHON_VERSION` | `3.12.7` |

## Run locally

```bash
pip install -r requirements.txt
python AMIL.py
```

## Deploy

Push to the private GitLab repo and connect it to Render (Singapore, Free plan).

- Build: `pip install -r requirements.txt`
- Start: `python AMIL.py`
