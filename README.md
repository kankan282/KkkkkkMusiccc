<div align="center">

# 𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂

**High-quality Telegram Group Voice Chat Music Bot**  
Python 3.11 · Pyrofork · PyTgCalls 3.x · FFmpeg · MongoDB · Railway-ready Docker

</div>

---

**SANA X MUSIC** plays 48 kHz stereo audio in Telegram group voice chats with smart song search, queue management, inline player controls and custom generated Now Playing cards. A song is found by name (or pasted YouTube link) and the audio is fetched as MP3 through a downloader API, so playback works even where YouTube refuses the host directly.

## ✨ Highlights
- 🎧 Styled **𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂** branding across panels, console and generated thumbnails
- 🔍 Smart `/play` and `/search` (title, artist, film & popularity ranking)
- 📂 Full queue controls: `/pause`, `/resume`, `/skip`, `/stop`, `/shuffle`, `/repeat`, `/move`, `/remove`, `/clearqueue`
- 🎵 Reply to any Telegram audio/voice message with `/play`
- 🔄 Accepts both **Pyrogram/Pyrofork** and **Telethon** session strings (auto-converted offline)
- 👑 Owner desk for **Botastra (`@Botastra`)** — stats, broadcast, DB cleanup, redacted `/logs`
- 🚂 Root-level `Dockerfile` + `railway.json` — owner branding in `config.py`, secrets via env vars

## 🚀 1-Click Deploy on Railway
1. Railway → **New Project → Deploy from GitHub repo** → select `kankan282/Roast-ai` (`main` branch).
2. `railway.json` + `Dockerfile` automatically configure **Root Directory `/`**, **1 replica**, **App Sleeping OFF**, and zero-overlap session handoff.
3. Optional overrides via Railway Variables (`BOT_TOKEN`, `API_HASH`, `MONGO_URL`, `STRING_SESSION`), optional Volume at **`/data`**, and deploy. Wait for `All systems ready · SANA X MUSIC` in logs.

📖 Full Hinglish guide & BotFather commands: **[SETUP_GUIDE.md](SETUP_GUIDE.md)** · Railway notes: **[RAILWAY.md](RAILWAY.md)**

## 🪟 Run on Windows (local)
1. Install **Python 3.11 (64-bit)** — `tgcrypto` has no wheels for 3.12+.
2. Double-click **`START_WINDOWS.bat`**. It creates `.venv`, installs `requirements.txt`, offers to install FFmpeg via winget when missing, then starts the bot.
3. Run only **one** instance per bot token / assistant session. Stop the Railway service before running locally, otherwise Telegram revokes the duplicated session.

## 🧪 Tests
```bash
pip install -r requirements.txt
# Requires ffmpeg & ffprobe on PATH for media tests:
python -m unittest discover -s tests
```

## 🙏 Credits
Built upon the self-hosted **Alice 2.x** music bot architecture (originally by Rishabh Anand / Thanos Pro), customized and re-branded as **SANA X MUSIC**.
