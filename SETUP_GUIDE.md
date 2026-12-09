# 🎧 𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂 — Direct Railway Deploy Guide

Yeh repo ab **100% SANA X MUSIC** hai — saare bot files repo ke **root (`/`)** mein hain. **Security note:** Repo filhal **Public** hai, isliye 4 secrets (`BOT_TOKEN`, `API_HASH`, `MONGO_URL`, `STRING_SESSION`) code se hata diye gaye hain — inhe **Railway → Variables** mein daalna hai (ya repo ko **Private** karo).

## ✅ Config status
- **Hardcoded (`config.py`):** Bot Name `𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂`, `API_ID = 27927621`, `OWNER_ID = 8954471152`, Owner `Botastra` (`@Botastra`)
- **Railway Variables mein daalne hain:** `BOT_TOKEN`, `API_HASH`, `MONGO_URL`, `STRING_SESSION`
- **STRING_SESSION:** Tumhara session **Telethon (DC 5)** format ka tha — ab `helpers/session_convert.py` startup par use **auto-convert** kar lega, toh tum apna Telethon string jaisa hai waisa hi Variable mein daal sakte ho (Pyrogram bhi chalega).
- **MONGO_URL:** Atlas ke `<password>` placeholder ke `< >` hata kar password likhna.
- **Music Source:** YouTube MP3 downloader APIs — `helpers/downloaders.py` mein ek list hai (ek se zyada host), bot inko order mein try karta hai aur jo host jawab na de use kuch der skip karta hai. Isliye ek host down hone par playback band nahi hota. Apna instance chahiye to `DOWNLOADER_API_URL` (sabse pehle try hoga) ya `DOWNLOADER_API_URLS` set karo — dono optional hain.

---

## 🚂 Railway par Direct Deploy (3 steps)

1. **[Railway](https://railway.com)** → **New Project** → **Deploy from GitHub repo** → **`kankan282/Roast-ai`** select karo.
2. Service → **Settings → Source**:
   - **Branch:** `main`
   - **Root Directory:** `/` *(default hi rehne do — sab files root mein hain)*
   - **Replicas:** `1` · **Serverless / App Sleeping:** `OFF`
3. Service → **Variables** → yeh 4 add karo: `BOT_TOKEN`, `API_HASH`, `MONGO_URL`, `STRING_SESSION`.
4. Service → **Settings → Volumes** → **Add Volume** → Mount Path: **`/data`** → Redeploy.
   - Domain generate karne ki zaroorat **nahi** hai (worker bot hai, koi web port nahi chahiye).
   - `railway.json` aur `Dockerfile` khud Python 3.11 + FFmpeg/FFprobe install karke `python main.py` start kar denge.

**Logs check karo:** Deployments → Logs mein yeh dikhna chahiye:
```text
Bot connected · SANA X MUSIC
Assistant connected
All systems ready · SANA X MUSIC
```

---

## 🎵 Telegram Group mein use karo
1. Bot ko group mein add karo aur **Admin** banao with:
   - **Invite Users via Link** (playback account auto-join ke liye — required)
   - **Manage Voice Chats** (VC auto-start ke liye)
2. Group ka **Voice Chat start** karo aur bhejo:
   ```text
   /play kesariya
   ```

---

## ⚠️ Playback account kyun zaroori hai (yeh code ki limitation nahi hai)

```
Bot account  →  VC join nahi kar sakta   ❌  (Telegram platform rule)
User account →  VC join kar sakta hai    ✅  (STRING_SESSION)
```

Telegram ka **Bot API voice chat ka koi surface hi nahi deta**. Bot token se group call me
join karna possible nahi — yeh har VC music bot ke saath same hai, PyTgCalls/BotFather/koi
library isse change nahi kar sakti.

Isliye ek **spare Telegram account** `STRING_SESSION` ke through VC me baithta hai aur audio
stream karta hai. Bot commands sunta hai, wo account gaana bajata hai.

**Kya mila tumhe (jo pehle nahi tha):**
- Account ka naam/ID ab **group chat me kabhi nahi** dikhta
- `/voicecheck` sirf batata hai configured hai ya nahi — identity nahi
- Auto-join: bot khud invite link banata hai, koi manual add nahi

**Ye account chahiye kyunki bina uske gaana baj hi nahi sakta** — Telegram ka rule hai,
hamara design nahi. Agar BotFather kabhi yeh feature de de, to server-side code unhe follow
karega.

### `@BotFather` → `/setcommands` ke liye paste karo:
```text
play - Play a song in VC
search - Search and choose a song
pause - Pause current song
resume - Resume playback
skip - Skip to next song
stop - Stop and leave VC
queue - Show song queue
now - Show current song
shuffle - Shuffle the queue
repeat - Repeat off / one / all
ping - Check bot speed & uptime
help - Open commands guide
```

### 👑 Owner-only commands (Private chat — sirf `8954471152` / `@Botastra`)
- `/stats` — uptime, groups, listeners & active streams
- `/broadcast users` ya `/broadcast groups` — kisi message ko reply karke sabko bhejo
- `/logs` ya `/logs 200` — sanitized logs (token, session, Mongo URI & password auto-hidden)
- `/dbstats`, `/top`, `/cleanusers`, `/cleanchats`

---

## 🛠 Troubleshooting (Railway logs)
- **`AuthKeyUnregistered` / `SessionRevoked`:** Session expire/revoke ho chuka hai — PC/Termux mein `python genstring.py` chala kar naya session `config.py` mein daalo.
- **Playback account join nahi ho raha:** Group mein bot ko **Invite Users** admin permission do. `/voicecheck` bhejo — exact fix dikha dega.
- **`AuthenticationFailed` (MongoDB):** MongoDB Atlas password `kankan28` hi hai na check karo (agar password mein sach mein `< >` ya `@ # /` hain toh URL-encode karna hoga). Atlas → Network Access mein `0.0.0.0/0` allow hona chahiye.
- **`ConfigurationError` (Pyrogram API_ID):** Session jis account ka hai woh valid hona chahiye; agar Telegram ne session reset kiya ho toh naya banao.

⚠️ **Security:** Repo Public hai — secrets sirf Railway Variables mein rakho, `config.py` mein commit mat karo. Agar secrets kabhi public branch par chale jayein toh `@BotFather` se token revoke karo, Telegram Devices se session terminate karo aur MongoDB password badal do.
