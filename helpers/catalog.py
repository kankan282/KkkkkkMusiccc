"""In-process music library provider: no third-party server or API key."""
import asyncio
import base64
import binascii
import html
import math
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from Crypto.Cipher import DES
from Crypto.Util.Padding import unpad


class MusicError(Exception):
    """An actionable music-provider failure safe to show in chat."""


class DownloadError(MusicError):
    """A transient download failure that can be retried."""


class MusicClient:
    endpoint = "https://www.jiosaavn.com/api.php"
    # Identifies this provider in track dicts and in /search picks.
    source_name = "jiosaavn"

    def __init__(self, directory="downloads", quality=320, max_mb=40):
        self.directory = Path(directory)
        self.quality = quality
        self.max_bytes = max_mb * 1024 * 1024
        self.session = None
        self.cache = {}
        self.download_lock = asyncio.Semaphore(3)
        self.inflight = {}

    async def http(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=90, connect=15, sock_read=20),
                connector=aiohttp.TCPConnector(limit=12, limit_per_host=6, ttl_dns_cache=300),
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.jiosaavn.com/"},
            )
        return self.session

    async def close(self):
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.session and not self.session.closed:
            await self.session.close()

    async def request(self, method, **params):
        session = await self.http()
        params.update(__call=method, _format="json", _marker="0", ctx="web6dot0", api_version="4")
        for attempt in range(3):
            try:
                async with session.get(self.endpoint, params=params) as response:
                    if response.status == 429 or response.status >= 500:
                        if attempt < 2:
                            await asyncio.sleep(1 + attempt)
                            continue
                    response.raise_for_status()
                    data = await response.json(content_type=None)
                    if not isinstance(data, dict):
                        raise MusicError("music library returned an unexpected response. Try again later.")
                    return data
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                if attempt == 2:
                    raise MusicError("music library is unavailable. Please try again shortly.") from exc
                await asyncio.sleep(1 + attempt)

    @staticmethod
    def track(item):
        info = item.get("more_info") or {}
        try:
            duration = int(info.get("duration") or item.get("duration") or 0)
        except (ValueError, TypeError):
            duration = 0
        return {
            "id": str(item.get("id", "")),
            "title": html.unescape(item.get("title") or item.get("song") or "Unknown song"),
            "artist": html.unescape(", ".join(a["name"] for a in info.get("artistMap", {}).get("primary_artists", []) if a.get("name")) or item.get("subtitle", "")),
            "duration": duration,
            "album": html.unescape(info.get("album") or ""),
            "year": str(item.get("year") or ""),
            "play_count": item.get("play_count"),
            "link": item.get("perma_url", "https://www.jiosaavn.com"),
            "thumbnail": (item.get("image") or "").replace("150x150", "500x500"),
            "encrypted_url": info.get("encrypted_media_url") or item.get("encrypted_media_url"),
            "quality": 320 if str(info.get("320kbps", "false")).lower() == "true" else 160,
            "source": "jiosaavn",
        }

    # Words that describe a *variant* of a song rather than the song itself.
    VARIANTS = {"remix", "lofi", "lo", "slowed", "reverb", "sped", "karaoke",
                "instrumental", "cover", "mashup", "live", "unplugged", "reprise",
                "version", "edit", "extended", "female", "male", "sad", "happy",
                "trap", "dj", "chill", "acoustic", "orchestral", "8d", "bass",
                "boosted", "nightcore", "reels", "short", "full", "video", "audio"}
    # Filler that appears in almost every query but never in a song title.
    STOPWORDS = {"song", "songs", "music", "gaana", "gana", "track", "play",
                 "please", "pls", "the", "a", "an", "of", "and", "with", "by",
                 "ka", "ki", "ke", "me", "mein", "se", "ko", "par", "from",
                 "latest", "new", "old", "best", "hit", "hits", "hd", "mp3"}
    # A resolve() result must cover at least this share of the meaningful query
    # words, otherwise the provider returned noise and we ask instead of guessing.
    MIN_COVERAGE = 0.5

    @staticmethod
    def words(value):
        return set(re.findall(r"[^\W_]+", html.unescape(str(value or "")).casefold()))

    @classmethod
    def intent(cls, query):
        """Meaningful query words, plus the variant words the user actually asked for."""
        wanted = cls.words(query) - cls.STOPWORDS
        return wanted, wanted & cls.VARIANTS

    @classmethod
    def base_title(cls, title):
        """Strip compilation metadata: 'Song (From "Film")' -> 'Song'."""
        return re.split(r'\s*[\(\[]\s*from\b', title, flags=re.I)[0].strip()

    @classmethod
    def coverage(cls, track, wanted):
        """Share of the query the track explains, counting the title fully.

        Title words outweigh secondary metadata: a compilation *album* called
        "Dilbar Remix" made "Pehli Pehli Baar Mohabbat" look like a 100% match
        for "dilbar 1999", which is exactly how the wrong song got played.
        """
        if not wanted:
            return 1.0
        title_words = cls.words(cls.base_title(track.get("title", "")))
        secondary = cls.words(" ".join((track.get("artist", ""),
                                        track.get("album", ""),
                                        str(track.get("year", ""))))) - title_words
        score = 0.0
        for word in wanted:
            if word in title_words:
                score += 1.0
            elif word in secondary:
                score += 0.5
        return score / len(wanted)

    @classmethod
    def search_rank(cls, track, query):
        """Rank by how well the *title* answers the query, then by popularity.

        Order matters. Folder-like metadata (album, artist) must never outrank
        the title, otherwise a compilation called "Dilbar Remix" beats the song
        the user typed. Variants are penalised unless the user asked for one,
        and the share of the title that the query explains breaks ties. Year
        words ("1999") only ever break ties, so a query like "dilbar 1999" still
        prefers the famous recording over an obscure same-year track.
        """
        wanted, requested_variants = cls.intent(query)
        title = cls.base_title(track["title"])
        title_words = cls.words(title)
        if not wanted:
            return (0.0, 0.0, 0.0, 0.0, 0)
        in_title = len(wanted & title_words) / len(wanted)
        title_fit = len(wanted & title_words) / max(len(title_words), 1)
        # 'Dilbar' must not win over 'Dilbar Dilbar' for the query "dilbar dilbar".
        extra_ok = 0.0 if title_words <= wanted else -len(title_words - wanted) / max(len(title_words), 1)
        unwanted_variant = bool((title_words & cls.VARIANTS) - requested_variants)
        year_match = bool(str(track.get("year") or "").strip()
                          and str(track.get("year")).strip() in wanted)
        try:
            popularity = round(math.log10(1 + max(0, int(track.get("play_count") or 0))), 1)
        except (ValueError, TypeError, OverflowError):
            popularity = 0
        return (in_title, not unwanted_variant, title_fit, extra_ok, year_match, popularity)

    @classmethod
    def relevant(cls, track, query):
        """True when the track plausibly *is* what was asked for."""
        wanted, _ = cls.intent(query)
        if not wanted:
            return True
        title_words = cls.words(cls.base_title(track.get("title", "")))
        # An exact title the user typed by name is always the right song, even
        # when the query also carries a year or artist the metadata lacks.
        if wanted and wanted <= title_words:
            return True
        # At least half of the query must be explained, and for a multi-word
        # query the title itself must carry the song name — not just the album.
        if cls.coverage(track, wanted) < cls.MIN_COVERAGE:
            return False
        return bool(title_words & wanted)

    async def search(self, query, limit=5, strict=False):
        query = query.strip()
        if not query or len(query) > 300:
            raise MusicError("Enter a song or artist name (up to 300 characters).")
        key = (query.casefold(), limit, strict)
        cached = self.cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        data = await self.request("search.getResults", q=query, n=max(30, limit), p=1)
        tracks = [self.track(i) for i in data.get("results", []) if i.get("type", "song") == "song"]
        tracks.sort(key=lambda track: self.search_rank(track, query), reverse=True)
        if strict:
            tracks = [track for track in tracks if self.relevant(track, query)]
        tracks = tracks[:limit]
        if len(self.cache) >= 200:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = (time.monotonic() + 300, tracks)
        return tracks

    async def resolve(self, query):
        if query.startswith("track:"):
            song_id = query[6:]
            if not re.fullmatch(r"[\w-]{1,32}", song_id):
                raise MusicError("Invalid song ID.")
            data = await self.request("song.getDetails", pids=song_id)
            songs = data.get("songs") or [v for v in data.values() if isinstance(v, dict) and v.get("id")]
        elif "://" in query:
            url = urlparse(query)
            parts = url.path.strip("/").split("/")
            if url.hostname not in {"www.jiosaavn.com", "jiosaavn.com"} or len(parts) < 3 or parts[0] != "song":
                raise MusicError("Use a music library song link, or search by song and artist name.")
            data = await self.request("webapi.get", token=parts[-1], type="song")
            songs = data.get("songs") or ([data] if data.get("id") else [])
        else:
            # Never fall back to "whatever ranked first": the provider happily
            # returns unrelated hits for a typo. Only accept a real match.
            matches = await self.search(query, 1, strict=True)
            if not matches:
                raise MusicError(
                    f'No song matched “{query[:60]}”.\n'
                    'Try “song name artist”, or use /search to pick from results.'
                )
            return matches[0]
        if not songs:
            raise MusicError("No matching song found. Try a song and artist name.")
        return self.track(songs[0])

    @staticmethod
    def valid_media_url(url):
        if not isinstance(url, str):
            return False
        try:
            parsed = urlparse(url)
            return (parsed.scheme == "https"
                    and (parsed.hostname or "").endswith(".saavncdn.com")
                    and parsed.username is None and parsed.password is None
                    and parsed.port in (None, 443))
        except ValueError:
            return False

    @classmethod
    def media_url(cls, encrypted_url, quality):
        """Resolve the provider's legacy URL envelope locally, not audio DRM.

        Only the ordinary encrypted_media_url field is supported. DRM fields
        are never consumed. CDN validation also applies to decoded values.
        """
        try:
            encrypted = base64.b64decode(encrypted_url.strip(), validate=True)
            decoded = unpad(DES.new(b"38346591", DES.MODE_ECB).decrypt(encrypted), 8).decode("utf-8")
        except (AttributeError, TypeError, ValueError, UnicodeError, binascii.Error) as exc:
            raise MusicError("Music provider returned an unsupported audio URL format.") from exc
        parsed = urlparse(decoded)
        if parsed.scheme == "http":
            decoded = parsed._replace(scheme="https").geturl()
        if not cls.valid_media_url(decoded):
            raise MusicError("Music provider returned an untrusted audio URL.")
        parsed = urlparse(decoded)
        # Real CDN paths look like '..._96_p.mp4' (the 'p' marks progressive
        # MP4). The old pattern required the digits to touch '.mp4', so the
        # rewrite silently never happened and every track played at the
        # provider's default 96 kbps no matter what MUSIC_QUALITY said.
        path, swaps = re.subn(
            r"_(?:12|48|96|160|320)(_p)?(\.mp4)$",
            lambda m: f"_{quality}{m[1] or ''}{m[2]}",
            parsed.path,
            flags=re.I,
        )
        if not swaps:
            # Unknown shape: keep the provider URL rather than guessing a path.
            # The download step still verifies it is real audio.
            path = parsed.path
        return parsed._replace(path=path).geturl()

    async def download(self, track):
        key = (track['id'], min(self.quality, track['quality']))
        task = self.inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._download_with_retry(track))
            self.inflight[key] = task
            def finished(done):
                self.inflight.pop(key, None)
                if not done.cancelled():
                    done.exception()  # Retrieve failures even if all callers cancelled.
            task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _download_with_retry(self, track):
        for attempt in range(3):
            try:
                return await self._download_once(track)
            except DownloadError:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.5 * (2 ** attempt))

    async def _download_once(self, track):
        if not re.fullmatch(r"[\w-]{1,32}", track["id"]):
            raise MusicError("music library returned an invalid song ID.")
        quality = min(self.quality, track["quality"])
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"audio_{track['id']}_{quality}.m4a"
        async with self.download_lock:
            if target.exists() and target.stat().st_size > 1024:
                return str(target)
            if not track["encrypted_url"]:
                raise MusicError("This track has no available audio stream.")
            url = self.media_url(track["encrypted_url"], quality)
            # Unique temporary files keep concurrent downloads and interruptions safe.
            import uuid
            temporary = target.with_suffix(f".{uuid.uuid4().hex}.part")
            try:
                session = await self.http()
                async with session.get(url, allow_redirects=False) as response:
                    response.raise_for_status()
                    if response.status != 200:
                        raise MusicError("Unexpected audio redirect. Please try another song.")
                    if not any(t in response.headers.get("Content-Type", "") for t in ("audio/", "video/", "octet-stream")):
                        raise MusicError("music library returned invalid audio.")
                    size = 0
                    with temporary.open("wb") as output:
                        async for chunk in response.content.iter_chunked(256 * 1024):
                            size += len(chunk)
                            if size > self.max_bytes:
                                raise MusicError("This track exceeds the configured download size limit.")
                            output.write(chunk)
                    if size < 1024:
                        raise MusicError("The audio download was empty or incomplete.")
                temporary.replace(target)
                return str(target)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise DownloadError("Audio download failed. Please try again.") from exc
            finally:
                temporary.unlink(missing_ok=True)
