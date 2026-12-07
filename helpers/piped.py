"""YouTube through Piped, an open-source YouTube API (github.com/TeamPiped).

Piped runs on someone else's server, so this bot never touches YouTube
directly: no cookies, no JS runtime, no datacenter-IP blocks, and no
`yt-dlp` upgrade treadmill when YouTube changes its player. That makes it a
much more reliable primary source than running yt-dlp in-process.

The trade-off is the opposite one: a public instance can be slow or down, so
several are tried and yt-dlp remains as the local fallback.

API shape used here (from TeamPiped/OpenAPI):

    GET /search?q=<query>&filter=videos   -> {items: [StreamItem]}
    GET /streams/<videoId>                -> {audioStreams: [Stream], ...}

A Stream carries ``url``, ``format`` (M4A/MP3/OPUS/WEBMA...), ``quality`` and
``mimeType``. The URL points at the instance's own proxy, which is what makes
downloads work from a datacenter at all.
"""
import asyncio
import logging
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from helpers.catalog import MusicError

log = logging.getLogger(__name__)

# Public API instances, in the order they are tried. Taken from
# TeamPiped/documentation content/docs/public-instances. They come and go, so
# a failure just moves to the next one.
DEFAULT_INSTANCES = (
    'https://pipedapi.kavin.rocks',
    'https://api.piped.yt',
    'https://pipedapi.adminforge.de',
    'https://pipedapi.drgns.space',
    'https://api.piped.private.coffee',
    'https://pipedapi.nosebs.ru',
    'https://pipedapi.owo.si',
    'https://pipedapi.ducks.party',
)

# Formats that are plain audio, best first. OPUS/WebM are kept last because the
# voice engine and ffprobe are happiest with m4a/mp3.
_AUDIO_ORDER = {'M4A': 0, 'MP3': 1, 'WEBMA': 2, 'WEBMA_OPUS': 3, 'OPUS': 4,
                'OGG': 5, 'FLAC': 6, 'WAV': 7}

_NOISE = re.compile(r'\s*[\(\[]\s*(?:official\s*)?(?:music\s*)?'
                    r'(?:video|audio|lyric[s]?|lyrical|mv|m/v|visuali[sz]er)\s*[\)\]]', re.I)


def clean_title(title):
    """'Song (Official Video)' -> 'Song'."""
    cleaned = _NOISE.sub('', title or '').strip(' -–—|')
    return cleaned or 'Unknown song'


def video_id_of(url):
    """Extract the id from '/watch?v=ID' (Piped) or a full YouTube URL."""
    match = re.search(r'(?:[?&]v=|youtu\.be/|/shorts/|/embed/|/watch\?v=)'
                      r'([A-Za-z0-9_-]{11})', str(url or ''))
    return match.group(1) if match else None


class PipedProvider:
    """Search and download YouTube audio through public Piped instances."""

    source_name = 'piped'

    def __init__(self, directory='downloads', quality=320, max_mb=40,
                 instances=None, timeout=20):
        self.directory = Path(directory)
        self.quality = quality
        self.max_bytes = max_mb * 1024 * 1024
        self.instances = list(instances or DEFAULT_INSTANCES)
        self.timeout = timeout
        self.session = None
        self.cache = {}
        self.download_lock = asyncio.Semaphore(2)
        self.inflight = {}
        # Instance health: a failing instance is skipped for a while instead of
        # costing every request a timeout.
        self.down_until = {}

    # -- plumbing ----------------------------------------------------------
    async def http(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout, connect=8),
                headers={'User-Agent': 'Mozilla/5.0 (compatible; SanaMusic/2)',
                         'Accept': 'application/json'},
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

    def _live_instances(self):
        now = time.monotonic()
        live = [i for i in self.instances if self.down_until.get(i, 0) < now]
        # If everything is marked down, try anyway rather than failing blindly.
        return live or list(self.instances)

    def _mark_down(self, instance, seconds=120):
        self.down_until[instance] = time.monotonic() + seconds
        log.warning('Piped instance %s unavailable for %ss', instance, seconds)

    async def _get(self, path):
        """Fetch a path from the first instance that answers."""
        session = await self.http()
        errors = []
        for instance in self._live_instances():
            url = instance.rstrip('/') + path
            try:
                async with session.get(url) as response:
                    if response.status == 429 or response.status >= 500:
                        self._mark_down(instance, 180)
                        errors.append(f'{instance}: HTTP {response.status}')
                        continue
                    if response.status != 200:
                        # 404 is about the video, not the instance.
                        errors.append(f'{instance}: HTTP {response.status}')
                        continue
                    data = await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                self._mark_down(instance)
                errors.append(f'{instance}: {type(exc).__name__}')
                continue
            if not isinstance(data, dict):
                errors.append(f'{instance}: unexpected payload')
                continue
            return data
        log.warning('All Piped instances failed for %s (%s)', path, '; '.join(errors[:3]))
        raise MusicError('YouTube is not reachable right now. Try again in a moment.')

    # -- search ------------------------------------------------------------
    async def search(self, query, limit=5, strict=False):
        query = (query or '').strip()
        if not query or len(query) > 300:
            raise MusicError('Enter a song or artist name (up to 300 characters).')
        key = ('search', query.casefold(), limit)
        cached = self.cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]

        from urllib.parse import quote
        data = await self._get(f'/search?q={quote(query)}&filter=videos')
        tracks = []
        for item in data.get('items') or []:
            if not isinstance(item, dict) or item.get('type', 'stream') != 'stream':
                continue
            video_id = video_id_of(item.get('url'))
            if not video_id:
                continue
            tracks.append({
                'id': video_id,
                'title': clean_title(item.get('title')),
                'artist': item.get('uploaderName') or '',
                'duration': int(item.get('duration') or 0),
                'album': '',
                'year': '',
                'play_count': item.get('views'),
                'link': f'https://www.youtube.com/watch?v={video_id}',
                'thumbnail': item.get('thumbnail') or '',
                'encrypted_url': None,
                'quality': self.quality,
                'source': 'piped',
            })
            if len(tracks) >= limit:
                break
        if len(self.cache) >= 100:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = (time.monotonic() + 300, tracks)
        return tracks

    # -- resolve -----------------------------------------------------------
    async def resolve(self, query):
        if query.startswith('track:'):
            video_id = query[6:]
        elif '://' in query or '/watch' in query:
            video_id = video_id_of(query)
        else:
            matches = await self.search(query, 1)
            if not matches:
                raise MusicError(f'No song matched “{query[:60]}” anywhere.')
            return matches[0]
        if not video_id or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
            raise MusicError('Invalid YouTube video ID.')

        data = await self._get(f'/streams/{video_id}')
        audio = self._pick_audio(data.get('audioStreams') or [])
        if audio is None:
            if data.get('livestream'):
                raise MusicError('That is a live stream, which cannot be added to the queue.')
            raise MusicError('That video has no playable audio. Pick another result.')
        duration = int(data.get('duration') or 0)
        return {
            'id': video_id,
            'title': clean_title(data.get('title')),
            'artist': data.get('uploader') or '',
            'duration': duration,
            'album': '',
            'year': '',
            'play_count': None,
            'link': f'https://www.youtube.com/watch?v={video_id}',
            'thumbnail': data.get('thumbnailUrl') or '',
            'encrypted_url': None,
            'quality': self.quality,
            'source': 'piped',
            'stream_url': audio.get('url'),
            'stream_format': audio.get('format') or '',
        }

    @staticmethod
    def _pick_audio(streams):
        """Choose the best plain-audio stream, preferring m4a then mp3."""
        usable = []
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            url = stream.get('url')
            if not url or not str(url).startswith('http'):
                continue
            fmt = (stream.get('format') or '').upper()
            if fmt and fmt not in _AUDIO_ORDER:
                continue  # a video format that slipped into audioStreams
            usable.append(stream)
        if not usable:
            return None
        usable.sort(key=lambda s: (_AUDIO_ORDER.get((s.get('format') or '').upper(), 99),
                                   s.get('bitrate') or 0))
        return usable[0]

    # -- download ----------------------------------------------------------
    async def download(self, track):
        key = track['id']
        task = self.inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._download_with_retry(track))

            def finished(done):
                self.inflight.pop(key, None)
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _download_with_retry(self, track):
        for attempt in range(2):
            try:
                return await self._download_once(track)
            except MusicError as exc:
                if attempt == 1:
                    raise
                log.info('Piped download retry for %s (%s)', track['id'], exc)
                await asyncio.sleep(1)
        raise MusicError('Audio download failed. Please try again.')

    async def _download_once(self, track):
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', str(track.get('id'))):
            raise MusicError('Piped returned an invalid video ID.')

        # A pick from /search has no stream URL yet; a resolved track does.
        stream_url = track.get('stream_url')
        if not stream_url:
            fresh = await self.resolve('track:' + track['id'])
            stream_url = fresh.get('stream_url')
        if not stream_url:
            raise MusicError('No audio stream is available for that video.')

        fmt = (track.get('stream_format') or '').upper()
        suffix = {'.m4a': '.m4a'}.get(
            {'M4A': '.m4a', 'MP3': '.mp3', 'OPUS': '.opus', 'OGG': '.ogg',
             'WEBMA': '.webm', 'WEBMA_OPUS': '.webm', 'FLAC': '.flac',
             'WAV': '.wav'}.get(fmt, '.m4a'))
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f'piped_{track["id"]}{suffix}'

        async with self.download_lock:
            if target.exists() and target.stat().st_size > 1024:
                return str(target)
            session = await self.http()
            import uuid
            temporary = target.with_suffix(f'.{uuid.uuid4().hex}.part')
            try:
                async with session.get(stream_url, allow_redirects=True) as response:
                    if response.status != 200:
                        raise MusicError('That audio stream is not available right now. '
                                         'Try another result.')
                    content_type = response.headers.get('Content-Type', '')
                    if not any(t in content_type for t in
                               ('audio/', 'video/', 'octet-stream', 'mpegurl')):
                        raise MusicError('The music source returned something that is not audio.')
                    size = 0
                    with temporary.open('wb') as output:
                        async for chunk in response.content.iter_chunked(256 * 1024):
                            size += len(chunk)
                            if size > self.max_bytes:
                                raise MusicError('This track exceeds the configured '
                                                 'download size limit.')
                            output.write(chunk)
                if size < 1024:
                    raise MusicError('The audio download was empty or incomplete. '
                                     'Try another result.')
                temporary.replace(target)
                return str(target)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise MusicError('Audio download failed. Please try again.') from exc
            finally:
                temporary.unlink(missing_ok=True)

    async def healthcheck(self):
        """Report the first instance that answers, for /voicecheck."""
        for instance in self._live_instances():
            try:
                async with (await self.http()).get(f'{instance}/healthcheck') as r:
                    if r.status == 200:
                        return instance
            except Exception:
                continue
        return None
