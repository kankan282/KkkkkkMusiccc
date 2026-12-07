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
            if not entry or not _safe_id(entry.get('id')):
                continue
            duration = int(entry.get('duration') or 0)
            tracks.append({
                'id': entry['id'],
                'title': _clean_title(entry.get('title')),
                'artist': entry.get('uploader') or entry.get('channel') or '',
                'duration': duration,
                'album': '',
                'year': '',
                'play_count': entry.get('view_count'),
                'link': entry.get('webpage_url') or f'https://www.youtube.com/watch?v={entry["id"]}',
                'thumbnail': self._thumbnail(entry),
                'encrypted_url': None,
                'quality': self.quality,
                'source': 'youtube',
            })
        return tracks[:limit]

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
            return await asyncio.to_thread(self._resolve_blocking, video_id)
        url = None
        if '://' in query:
            if not re.search(r'(?:youtube\.com|youtu\.be)/', query):
                raise MusicError('Use a YouTube link, or search by song name.')
            url = query
        if url is None:
            matches = await self.search(query, 1)
            if not matches:
                raise MusicError(f'No song matched “{query[:60]}” anywhere.')
            return await asyncio.to_thread(self._resolve_blocking, matches[0]['id'])
        return await asyncio.to_thread(self._resolve_blocking, url)

    def _resolve_blocking(self, target):
        import yt_dlp

        options = dict(self._base_options())
        options.update(skip_download=True, format='bestaudio/best')
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.sanitize_info(
                    ydl.extract_info(target, download=False, process=False)
                ) or {}
                if info.get('_type') == 'url' or 'entries' in info:
                    # A search/link expansion: take the first real video.
                    entries = info.get('entries') or []
                    info = entries[0] if entries else {}
        except Exception as exc:
            log.warning('YouTube resolve failed for %r (%s)', target, type(exc).__name__)
            raise MusicError('The YouTube backup source could not open that video.') from exc
        if not _safe_id(info.get('id')):
            raise MusicError('No matching song found on YouTube. Try a song and artist name.')
        duration = int(info.get('duration') or 0)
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
        options.update(
            format='bestaudio[ext=m4a]/bestaudio/best',
            outtmpl=target_template,
            overwrites=True,
            postprocessors=[{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'm4a',
                'preferredquality': str(min(self.quality, 320)),
            }],
        )

        def size_hook(status):
            if status.get('status') == 'downloading':
                downloaded = status.get('downloaded_bytes') or 0
                if downloaded > self.max_bytes:
                    raise MusicError('This track exceeds the configured download size limit.')

        options['progress_hooks'] = [size_hook]
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(f'https://www.youtube.com/watch?v={video_id}',
                                        download=True)
                info = ydl.sanitize_info(info) or {}
                path = info.get('requested_downloads', [{}])[0].get('filepath')
                if not path:
                    path = ydl.prepare_filename(info)
        except MusicError:
            raise
        except Exception as exc:
            log.warning('YouTube download failed for %s (%s)', video_id, type(exc).__name__)
            raise MusicError('Could not download this song from YouTube. Try another result.') from exc
        candidate = Path(path)
        if not candidate.exists():
            # The post-processor may have changed the extension.
            for sibling in self.directory.glob(f'yt_{video_id}.*'):
                if sibling.suffix != '.part':
                    candidate = sibling
                    break
        if not candidate.exists() or candidate.stat().st_size < 1024:
            raise MusicError('The YouTube download was empty or incomplete.')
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
