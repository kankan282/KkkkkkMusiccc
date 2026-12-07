# Deploy 𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂 on Railway

SANA X MUSIC runs as a background worker from the **repository root**. The root `Dockerfile` installs Python 3.11, FFmpeg/FFprobe and all pinned dependencies; `railway.json` selects the Dockerfile builder, enforces `numReplicas: 1`, `sleepApplication: false`, and disables zero-downtime overlap (`overlapSeconds: 0`) so two instances never share the same Telegram session.

> ⚠️ **This repository is currently PUBLIC.** Do NOT commit secrets to `config.py` — set them in Railway → Variables.

## Configuration
- Hardcoded in `config.py`: `API_ID = 27927621`, `OWNER_ID = 8954471152`, `OWNER_NAME = "Botastra"`, `OWNER_USERNAME = "@Botastra"`.
- **Required Railway Variables:** `BOT_TOKEN`, `API_HASH`, `MONGO_URL`, `STRING_SESSION`.
- Both **Telethon v1** and **Pyrogram/Pyrofork** session strings work — `helpers/session_convert.py` auto-converts Telethon sessions at startup.
- Optional overrides: `LOG_GROUP_ID`, `SUPPORT_GROUP`, `SUPPORT_CHANNEL`, `MUSIC_QUALITY`.

## Deploy steps
1. Railway → **New Project** → **Deploy from GitHub repo** → `kankan282/Roast-ai`.
2. **Settings → Source:** Branch `main`, **Root Directory `/`**.
3. **Variables:** add `BOT_TOKEN`, `API_HASH`, `MONGO_URL`, `STRING_SESSION`.
4. **Settings → Volumes:** attach a Volume at **`/data`** (the image sets `SESSION_DIR=/data` so the bot session survives redeploys; do not mount at `/app`).
5. **Settings → Deploy:** **1 replica**, disable **Serverless / App Sleeping**, leave Start Command at Docker default and HTTP healthcheck blank. **No public domain needed.**
6. Check logs for **`All systems ready · SANA X MUSIC`**. Stop any other instance using the same bot token / assistant session first.

## Verify
- Private chat: `/start` and `/ping` answer with SANA X MUSIC artwork.
- Group: make the bot an **admin** with **Invite Users** and **Manage Voice Chats**, start a Voice Chat, then send `/play kesariya`.

## Updates & logs
- In-bot `/update` is disabled by default so hardcoded config and custom branding cannot be overwritten; push to GitHub and Railway redeploys automatically.
- Owner-only `/logs` in private chat returns sanitized diagnostics — hardcoded token, session, Mongo URI and embedded Mongo password are redacted.
