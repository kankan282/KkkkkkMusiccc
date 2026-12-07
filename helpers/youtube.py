"""Second music source: YouTube audio through yt-dlp.

The JioSaavn catalogue is deep for film music but thin for indie, live
recordings and anything regional. When a search returns nothing (or a track
has no streamable URL), this provider gives the request another chance
instead of telling the admin "no song matched".

yt-dlp is used as a library, not a subprocess: it already knows how to pick a
playable audio format, and the Docker image ships the ffmpeg it needs to
remux. Every yt-dlp call is wrapped in ``asyncio.to_thread`` because its
extraction is synchronous and can block for seconds.
"""
import asyncio
import logging
import re
import shutil
import time
from pathlib import Path

from helpers.catalog import MusicError

log = logging.getLogger(__name__)

# Video titles are marketing copy, not song titles: "Song Name (Official Video)
# ft. Someone | Label". Strip the noisiest parts so chat shows a readable name.
_NOISE = re.compile(
    r'\s*[\(\[]\s*(?:official\s*)?(?:music\s*)?(?:video|audio|lyric[s]?|lyrical|'
    r'mv|m/v|visuali[sz]er|teaser|trailer|full\s*song|hd|4k)\s*[\)\]]'
    r'|\s*[\(\[][^\)\]]{0,40}(?:official|lyrics?)[^\)\]]{0,40}[\)\]]'
    r'|\|\s*[^|]{0,40}$',
    re.I,
)


def _clean_title(title):
    title = _NOISE.sub('', title or '').strip(' -–—|')
    return title or 'Unknown song'


def _safe_id(value):
    """YouTube ids are URL-safe base64; anything else is refused."""
    return bool(re.fullmatch(r'[A-Za-z0-9_-]{6,20}', str(value or '')))


def _ffmpeg_available():
    """True when ffmpeg is on PATH. Checked once, never per download."""
    global _FFMPEG
    if _FFMPEG is None:
        _FFMPEG = shutil.which('ffmpeg') is not None
        if not _FFMPEG:
            log.warning('ffmpeg not found; YouTube audio will not be remuxed')
    return _FFMPEG


_FFMPEG = None


def _seconds(value):
    """Coerce whatever yt-dlp reports as a duration into whole seconds.

    Flat listings sometimes return None, a float, or a numeric string; the
    previous ``int(... or 0)`` raised on the float case and produced 0 (which
    then looked like a zero-length song) on the others.
    """
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0
    if not seconds or seconds != seconds or seconds < 0:  # None, '', NaN, negative
        return 0
    return int(seconds)


class YouTubeProvider:
    """Search YouTube and download one audio stream per video id."""

    # Identifies this provider in track dicts and in /search picks.
    source_name = 'youtube'

    def __init__(self, directory='downloads', quality=320, max_mb=40):
        self.directory = Path(directory)
        self.quality = quality
        self.max_bytes = max_mb * 1024 * 1024
        self.download_lock = asyncio.Semaphore(2)
        self.cache = {}
        self.inflight = {}

    # -- configuration -----------------------------------------------------
    @staticmethod
    def _base_options():
        return {
            'quiet': True,
            'no_warnings': True,
            'noprogress': True,
            'no_color': True,
            'noplaylist': True,
            'socket_timeout': 20,
            'retries': 3,
            'extractor_retries': 2,
            'cachedir': '/tmp/yt-dlp-cache',
            # Do NOT pin a player client. yt-dlp picks a working default and,
            # when no JavaScript runtime is installed, automatically falls back
            # to its jseless client instead of failing on a PO-token wall.
            # Pinning 'web_safari' here (as an earlier version did) forced a
            # client that requires a PO token and no JS runtime in the image,
            # so every download 403'd in production while working locally.
            'extractor_args': {'youtube': {'player_client': ['default']}},
            # Modest throttle: YouTube rate-limits bursts from one IP, and a
            # music bot downloads several tracks in a row.
            'sleep_interval_requests': 0.5,
            'concurrent_fragment_downloads': 1,
            'http_headers': {
                'Accept-Language': 'en-US,en;q=0.9',
            },
        }

    @staticmethod
    def _config_options():
        """Optional cookies / proxy from the environment.

        Both are off by default. They exist because YouTube treats datacenter
        IPs much more harshly than home connections, and on some hosts the
        only way past "Sign in to confirm you are not a bot" is a cookie file
        or an outbound proxy. Neither is ever committed to the repository.
        """
        options = {}
        try:
            from config import Config
            cookies = getattr(Config, 'YT_COOKIES_FILE', '') or ''
            proxy = getattr(Config, 'YT_PROXY', '') or ''
        except Exception:
            return options
        if cookies:
            from pathlib import Path
            if Path(cookies).is_file():
                options['cookiefile'] = cookies
                log.info('YouTube: using cookie file %s', cookies)
            else:
                log.warning('YouTube: YT_COOKIES_FILE set but %s is not readable', cookies)
        if proxy:
            options['proxy'] = proxy
            log.info('YouTube: routing through the configured proxy')
        return options

    @staticmethod
    def js_runtime():
        """Name of the JavaScript runtime yt-dlp found, or None.

        yt-dlp needs one to solve YouTube's player signatures. Without it
        extraction still works but silently loses some formats, so the
        deployment check reports which case it is in.
        """
        try:
            import yt_dlp  # noqa: F401  (populates the runtime registry)
            from yt_dlp.globals import supported_js_runtimes
            for name, runtime_cls in supported_js_runtimes.value.items():
                info = getattr(runtime_cls(path=None), 'info', None)
                if info is not None and getattr(info, 'supported', False):
                    return f'{info.name} {info.version}'
        except Exception:
            pass
        return None

    # -- search ------------------------------------------------------------
    async def search(self, query, limit=5, strict=False):
        query = (query or '').strip()
        if not query or len(query) > 300:
            raise MusicError('Enter a song or artist name (up to 300 characters).')
        key = ('search', query.casefold(), limit)
        cached = self.cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        tracks = await asyncio.to_thread(self._search_blocking, query, limit)
        if len(self.cache) >= 100:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = (time.monotonic() + 300, tracks)
        return tracks

    def _search_blocking(self, query, limit):
        import yt_dlp

        options = dict(self._base_options())
        options.update(self._config_options())
        # Flat extraction returns the result list without visiting every video:
        # much faster, and enough to render a picker.
        options.update(extract_flat='in_playlist', skip_download=True)
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(f'ytsearch{max(limit, 5)}:{query}',
                                        download=False)
                info = ydl.sanitize_info(info) or {}
        except Exception as exc:  # yt-dlp raises DownloadError and friends
            log.warning('YouTube search failed for %r (%s)', query, type(exc).__name__)
            raise MusicError('The YouTube backup source is unavailable right now.') from exc
        tracks = []
        for entry in info.get('entries') or []:
            if not entry:
                continue
            # Flat search results sometimes omit 'id' but always carry a url.
            # Dropping such an entry silently made whole searches look empty,
            # which reads to the admin as "no song matched".
            video_id = self._entry_id(entry)
            if not video_id:
                continue
            duration = _seconds(entry.get('duration'))
            tracks.append({
                'id': video_id,
                'title': _clean_title(entry.get('title')),
                'artist': entry.get('uploader') or entry.get('channel') or '',
                'duration': duration,
                'album': '',
                'year': '',
                'play_count': entry.get('view_count'),
                'link': (entry.get('webpage_url') or entry.get('url')
                         or f'https://www.youtube.com/watch?v={video_id}'),
                'thumbnail': self._thumbnail(entry),
                'encrypted_url': None,
                'quality': self.quality,
                'source': 'youtube',
            })
        return tracks[:limit]

    @staticmethod
    def _entry_id(entry):
        """Recover a video id from an entry, falling back to its URL."""
        video_id = entry.get('id')
        if _safe_id(video_id):
            return str(video_id)
        url = entry.get('url') or entry.get('webpage_url') or ''
        match = re.search(r'(?:[?&]v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})', str(url))
        if match and _safe_id(match.group(1)):
            return match.group(1)
        return None

    @staticmethod
    def _thumbnail(entry):
        thumb = entry.get('thumbnail')
        if not thumb:
            thumbs = entry.get('thumbnails') or []
            thumb = thumbs[-1].get('url') if thumbs else ''
        return thumb or ''

    # -- resolve -----------------------------------------------------------
    async def resolve(self, query):
        if query.startswith('track:'):
            video_id = query[6:]
            if not _safe_id(video_id):
                raise MusicError('Invalid YouTube video ID.')
            # A bare id is not a URL yt-dlp accepts, so wrap it. Skipping the
            # search here also means a pick costs one request, not three.
            return await asyncio.to_thread(self._resolve_blocking,
                                           self._watch_url(video_id))
        if '://' in query:
            if not re.search(r'(?:youtube\.com|youtu\.be)/', query):
                raise MusicError('Use a YouTube link, or search by song name.')
            return await asyncio.to_thread(self._resolve_blocking, query)
        matches = await self.search(query, 1)
        if not matches:
            raise MusicError(f'No song matched “{query[:60]}” anywhere.')
        # The search row already carries title, artist and duration, so hand
        # it straight back. The download step fetches metadata itself.
        return matches[0]

    @staticmethod
    def _watch_url(video_id):
        return f'https://www.youtube.com/watch?v={video_id}'

    @staticmethod
    def _explain(exc):
        """Turn yt-dlp's stderr into something a group member can act on.

        Order matters here: yt-dlp's "Requested format is not available"
        contains both 'format' and 'available', so the format case has to be
        checked before the generic unavailability one.
        """
        text = str(exc).lower()
        if 'private' in text:
            return 'That video is private. Pick another result.'
        if 'sign in' in text or 'not a bot' in text or 'age-restricted' in text:
            return 'That video needs a sign-in. Pick another result.'
        if any(t in text for t in ('timed out', 'timeout', 'connection', 'ssl',
                                   'temporary failure', 'network', 'name resolution')):
            return ('YouTube is not reachable from this server right now. '
                    'Try again in a moment.')
        if 'unsupported url' in text or 'is not a valid url' in text:
            return 'That link is not a YouTube video.'
        if 'format' in text:
            return 'That video has no playable audio. Pick another result.'
        if 'unavailable' in text or 'not available' in text:
            return 'That video is unavailable. Pick another result.'
        return 'YouTube could not open that video. Try another result.'

    def _resolve_blocking(self, target):
        import yt_dlp

        options = dict(self._base_options())
        options.update(self._config_options())
        # process=False skipped the expansion that turns a search or a redirect
        # into a real video, which is exactly how "could not open that video"
        # happened. Let yt-dlp process the result and index the generator
        # properly when it is a playlist-shaped response.
        options.update(skip_download=True, format='bestaudio/best')
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.sanitize_info(ydl.extract_info(target, download=False)) or {}
                if info.get('_type') in ('playlist', 'multi_video') or 'entries' in info:
                    # entries can be a lazy generator; indexing it raised.
                    first = next((e for e in (info.get('entries') or []) if e), None)
                    info = first or {}
        except Exception as exc:
            log.warning('YouTube resolve failed for %r (%s): %s',
                        target, type(exc).__name__, str(exc)[:200])
            raise MusicError(self._explain(exc)) from exc
        if not _safe_id(info.get('id')):
            raise MusicError('No matching song found on YouTube. Try a song and artist name.')
        duration = _seconds(info.get('duration'))
        return {
            'id': info['id'],
            'title': _clean_title(info.get('title')),
            'artist': info.get('uploader') or info.get('channel') or '',
            'duration': duration,
            'album': '',
            'year': str(info.get('release_year') or ''),
            'play_count': info.get('view_count'),
            'link': info.get('webpage_url') or f'https://www.youtube.com/watch?v={info["id"]}',
            'thumbnail': self._thumbnail(info),
            'encrypted_url': None,
            'quality': self.quality,
            'source': 'youtube',
        }

    # -- download ----------------------------------------------------------
    async def download(self, track):
        key = track['id']
        task = self.inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._download_with_retry(track))

            def finished(done):
                self.inflight.pop(key, None)
                if not done.cancelled():
                    done.exception()  # Retrieve failures even if all callers cancelled.
            task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _download_with_retry(self, track):
        for attempt in range(2):
            try:
                return await asyncio.to_thread(self._download_blocking, track)
            except MusicError:
                if attempt == 1:
                    raise
                await asyncio.sleep(1)
        raise MusicError('Audio download failed. Please try again.')

    def _download_blocking(self, track):
        import yt_dlp

        video_id = track['id']
        if not _safe_id(video_id):
            raise MusicError('YouTube returned an invalid video ID.')
        self.directory.mkdir(parents=True, exist_ok=True)
        # yt-dlp needs ffmpeg to remux; the image ships it. Post-processors pick
        # m4a so the voice engine receives the same container as JioSaavn.
        target_template = str(self.directory / f'yt_{video_id}.%(ext)s')
        options = dict(self._base_options())
        options.update(self._config_options())
        options.update(
            # Prefer an already-AAC stream: m4a is what the voice engine
            # wants, and taking it as-is avoids a lossy re-encode.
            format='bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]/bestaudio/best',
            outtmpl=target_template,
            overwrites=True,
        )
        # 'best' remuxes into the matching container instead of re-encoding, so
        # the listener hears what YouTube served. Without ffmpeg the remux
        # cannot run at all, so the post-processor is only added when the
        # binary is actually present — otherwise the raw stream is kept, which
        # is still playable and much better than failing the whole download.
        if _ffmpeg_available():
            options['postprocessors'] = [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'best',
            }]
        else:
            log.warning('ffmpeg is missing; keeping the raw YouTube audio stream')

        def size_hook(status):
            if status.get('status') == 'downloading':
                downloaded = status.get('downloaded_bytes') or 0
                if downloaded > self.max_bytes:
                    raise MusicError('This track exceeds the configured download size limit.')

        options['progress_hooks'] = [size_hook]
        path = None
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.sanitize_info(
                    ydl.extract_info(self._watch_url(video_id), download=True)
                ) or {}
                # After post-processing the real file is reported per download,
                # under 'filepath' (not 'filename', which is what a pre-process
                # list contained). Fall back through the other known keys.
                for entry in info.get('requested_downloads') or []:
                    candidate = entry.get('filepath') or entry.get('filename')
                    if candidate and Path(candidate).exists():
                        path = candidate
                        break
                if path is None:
                    path = ydl.prepare_filename(info)
        except MusicError:
            raise
        except Exception as exc:
            log.warning('YouTube download failed for %s (%s): %s',
                        video_id, type(exc).__name__, str(exc)[:200])
            raise MusicError(self._explain(exc)) from exc

        candidate = Path(path) if path else None
        if candidate is None or not candidate.exists():
            # The post-processor may have changed the extension (.webm -> .m4a).
            for sibling in self.directory.glob(f'yt_{video_id}.*'):
                if sibling.suffix not in ('.part', '.ytdl'):
                    candidate = sibling
                    break
        if candidate is None or not candidate.exists() or candidate.stat().st_size < 1024:
            raise MusicError('The YouTube download was empty or incomplete. '
                             'Try another result.')
        if candidate.stat().st_size > self.max_bytes:
            candidate.unlink(missing_ok=True)
            raise MusicError('This track exceeds the configured download size limit.')
        return str(candidate)


    async def close(self):
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.inflight.clear()
