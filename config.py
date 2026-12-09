"""SANA X MUSIC — hardcoded configuration with optional environment overrides."""
import os
import sys
from urllib.parse import quote
import dotenv
from helpers.version import BOT_NAME, STYLED_NAME

if os.path.exists("Config.env"):
    dotenv.load_dotenv("Config.env")

# ╔══════════════════════════════════════════════════════════════════════╗
# ║                 𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂  —  HARDCODED SETTINGS                 ║
# ║  Secrets Railway Variables (env) se aate hain; IDs neeche set hain.     ║
# ╚══════════════════════════════════════════════════════════════════════╝

API_ID = 27927621
API_HASH = os.environ.get("API_HASH", "215cf515816dd24024bc85b4873afac3").strip()  # Set in Railway Variables (repo public hone par secret mat rakho)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9215188472:AAFVlt9KHGHyXmRfpQEr3no8321A4a9m664").strip()  # Set in Railway Variables
OWNER_ID = 8954471152
OWNER_NAME = "Botastra"
OWNER_USERNAME = "@Botastra"

MONGO_URL = os.environ.get("MONGO_URL", "mongodb+srv://wpmandi:kankan28@cluster0.eiuktwp.mongodb.net/").strip()  # Set in Railway Variables

# Telethon (1...) aur Pyrogram (BQ...) dono session strings chalte hain —
# helpers/session_convert.py startup par Telethon ko auto-convert karta hai.
STRING_SESSION = os.environ.get("STRING_SESSION", "1BVtsOIIBu47uhhuktjWTDX6-Glgr7h17x7Xq_5PAs9DROA0LdkF8PgO56HcDWpeUQrtj8TmT5RkjFMh7gO4rgZNXwJnb5z4IV2G9nlt7LS72ptfTTnIo7LRKvExKHPz13R245YL1I0JcmXsEsI_334ooh535bWQOYZr1-ApEwhCPV0fHfjxLdPQLF2aWr7h-OVzjCoUgYVkVjH_rhYVi28ILwRlNk9aGBToVXo9BQ2p7kM-Hx4bxH96X95-9KKd0G_f4NUuOHxzntVQwA5cWuqtJx0SOYn0sVNvsb1tzDSqqtOL9FSx9UqV86kRQBOC92NwW8Pr5ivaF9jxCX3TDgJL7AhfIq2o=").strip()  # Set in Railway Variables (Pyrogram ya Telethon dono chalega)

# ── 🟢 OPTIONAL: Apne hisaab se badal sakte ho ──────────────────────────
LOG_GROUP_ID = 0            # Private log group ka ID (-100...), warna 0 rehne do
SUPPORT_GROUP = ""          # e.g. "https://t.me/YourSupportGroup" (khali = button hidden)
SUPPORT_CHANNEL = ""        # e.g. "https://t.me/YourChannel" (khali = button hidden)
DB_NAME = "SanaXMusic"      # MongoDB database name


def _clean(value) -> str:
    """Strip surrounding whitespace and accidental wrapping quotes from env/config strings."""
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    return text


def _int(value, default=0):
    try:
        return int(_clean(value))
    except (TypeError, ValueError):
        return default


def _normalize_mongo_url(raw: str) -> str:
    """Clean common MongoDB Atlas copy-paste mistakes (e.g. `:<password>@` angle brackets or unescaped chars)."""
    url = _clean(raw)
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    userinfo, hostpart = rest.rsplit("@", 1)
    if ":" not in userinfo:
        return url
    user, password = userinfo.split(":", 1)
    if len(password) >= 2 and password.startswith("<") and password.endswith(">"):
        password = password[1:-1]
    if "%" not in password:
        password = quote(password, safe="")
    if "%" not in user:
        user = quote(user, safe="")
    return f"{scheme}://{user}:{password}@{hostpart}"


class Config:
    API_ID = _int(os.getenv("API_ID"), 0) or _int(API_ID, 0)
    API_HASH = _clean(os.getenv("API_HASH") or API_HASH)
    BOT_TOKEN = _clean(os.getenv("BOT_TOKEN") or BOT_TOKEN)
    STRING_SESSION = "".join(_clean(os.getenv("STRING_SESSION") or STRING_SESSION).split())
    MONGO_URL = _normalize_mongo_url(os.getenv("MONGO_URL") or MONGO_URL)
    OWNER_ID = _int(os.getenv("OWNER_ID"), 0) or _int(OWNER_ID, 8954471152)
    LOG_GROUP_ID = _int(os.getenv("LOG_GROUP_ID"), 0) or _int(LOG_GROUP_ID, 0)

    SESSION_DIR = _clean(os.getenv("SESSION_DIR") or ".") or "."
    MUSIC_QUALITY = _int(os.getenv("MUSIC_QUALITY"), 320)
    MAX_DOWNLOAD_MB = max(1, _int(os.getenv("MAX_DOWNLOAD_MB"), 40))
    MAX_TRACK_MINUTES = max(1, _int(os.getenv("MAX_TRACK_MINUTES"), 30))
    MAX_QUEUE_SIZE = max(1, _int(os.getenv("MAX_QUEUE_SIZE"), 50))

    SUPPORT_GROUP = _clean(os.getenv("SUPPORT_GROUP", SUPPORT_GROUP))
    SUPPORT_CHANNEL = _clean(os.getenv("SUPPORT_CHANNEL", SUPPORT_CHANNEL))
    OWNER_NAME = _clean(os.getenv("OWNER_NAME", OWNER_NAME)) or "Boss"
    OWNER_USERNAME = _clean(os.getenv("OWNER_USERNAME", OWNER_USERNAME))
    DB_NAME = _clean(os.getenv("DB_NAME", DB_NAME)) or "SanaXMusic"

    if MUSIC_QUALITY not in (96, 160, 320):
        MUSIC_QUALITY = 320

    # Where audio comes from: one YouTube MP3 downloader API.
    #
    # Finding the song uses yt-dlp's flat YouTube search (metadata only), and
    # the API turns the chosen video id into a downloadable MP3. A host that
    # YouTube refuses to serve can still play, because the API does the part
    # YouTube blocks.
    #
    # There is no single address any more. One host is one point of failure,
    # and a host that Railway cannot route to looks identical to a host that
    # is down. helpers/downloaders.py ships a list of known APIs, each with
    # an adapter for its response shape; the bot tries them in order and
    # skips one that stops answering.
    #
    # DOWNLOADER_API_URL, when set, is tried first: that is how a private
    # instance (or a replacement host) wins over the public list.
    DOWNLOADER_API_URL = _clean(os.getenv("DOWNLOADER_API_URL", "")).rstrip("/")
    # A full override list, comma-separated. Either name=url to reuse a known
    # adapter ("yupra=https://my.mirror"), or a bare URL.
    DOWNLOADER_API_URLS = _clean(os.getenv("DOWNLOADER_API_URLS", ""))
    # Optional: if the API needs a key, it is sent as Authorization: Bearer.
    DOWNLOADER_API_KEY = _clean(os.getenv("DOWNLOADER_API_KEY", ""))

    # Optional: a path to a cookies.txt file exported from a browser. YouTube
    # is stricter with datacenter IPs than with home connections, and a
    # logged-in cookie file is the reliable way to get past "Sign in to
    # confirm you are not a bot". Empty means never read cookies — the public
    # repository must not ship any.
    YT_COOKIES_FILE = _clean(os.getenv("YT_COOKIES_FILE", ""))
    # Optional: a proxy URL for the same reason, e.g. http://user:pass@host:port
    YT_PROXY = _clean(os.getenv("YT_PROXY", ""))

    @classmethod
    def missing_required(cls):
        required = ("API_ID", "API_HASH", "BOT_TOKEN", "STRING_SESSION", "MONGO_URL", "OWNER_ID")
        return [name for name in required if not getattr(cls, name)]

    @classmethod
    def validate(cls):
        missing = cls.missing_required()
        if not missing:
            return
        print(f"\n{STYLED_NAME} ({BOT_NAME}) — Configuration Incomplete!\n")
        print("Ye values config.py / Railway Variables mein missing hain: " + ", ".join(missing) + "\n")
        sys.exit(1)
