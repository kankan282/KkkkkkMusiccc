"""JioSaavn through saavn.dev, a hosted API (github.com/sumitkolhe/jiosaavn-api).

This is the safety net. Every YouTube route depends on YouTube being willing
to serve the request, and on a datacenter IP that is exactly what stops
working. saavn.dev is a different catalogue on different infrastructure, so
when YouTube answers "not reachable" this can still return the song.

Why a second JioSaavn client instead of reusing helpers/catalog.py: that one
talks to jiosaavn.com directly and decrypts the legacy URL envelope. saavn.dev
already returns plain, ready-to-use download links, so a request here is a
single GET with no decryption and no HTML scraping.

API shape (saavn.dev/docs):

    GET /api/search/songs?query=<q>&limit=<n>
        -> {success, data: {results: [{id, name, duration, artists, ...}]}}
    GET /api/songs/<id>
        -> {success, data: [{id, name, downloadUrl: [{quality, url}]}]}
"""
import asyncio
import html
import logging
import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import aiohttp

from helpers.catalog import MusicError

log = logging.getLogger(__name__)

DEFAULT_BASE = 'https://saavn.dev'

_NOISE = re.compile(r'\s*[\(\[]\s*(?:from|official|music|video|audio|lyric[s]?)[^\)\]]*[\)\]]', re.I)


def clean_title(title):
    cleaned = _NOISE.sub('', title or '').strip(' -–—|')
    return html.unescape(cleaned) or 'Unknown song'


def _artist(item):
    """saavn.dev exposes artists as an object with a primary list."""
    artists = item.get('artists')
    if isinstance(artists, dict):
        primary = artists.get('primary') or []
        names = [a.get('name') for a in primary if isinstance(a, dict) and a.get('name')]
        if names:
            return ', '.join(html.unescape(n) for n in names)
    if isinstance(artists, list):
        names = [a.get('name') for a in artists if isinstance(a, dict) and a.get('name')]
        if names:
            return ', '.join(html.unescape(n) for n in names)
    return html.unescape(item.get('primaryArtists') or item.get('subtitle') or '')


def _quality_of(url):
    """JioSaavn CDN paths carry the bitrate: '..._320.mp4' -> 320."""
    match = re.search(r'_(\d{2,3})\.(?:mp4|m4a|mp3)$', urlparse(str(url or '')).path)
    return int(match.group(1)) if match else 0


class SaavnApiProvider:
    """Search and download through the hosted JioSaavn API."""

    source_name = 'saavnapi'

    def __init__(self, directory='downloads', quality=320, max_mb=40,
                 base_url=DEFAULT_BASE, timeout=20):
        self.directory = Path(directory)
        self.quality = quality
        self.max_bytes = max_mb * 1024 * 1024
        self.base_url = (base_url or DEFAULT_BASE).rstrip('/')
        self.timeout = timeout
        self.session = None
        self.cache = {}
        self.download_lock = asyncio.Semaphore(3)
        self.inflight = {}

    async def http(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout, connect=8),
                headers={'User-Agent': 'SanaMusic/2', 'Accept': 'application/json'},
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

    async def _get(self, path):
        session = await self.http()
        url = self.base_url + path
        try:
            async with session.get(url) as response:
                if response.status != 200:
                    raise MusicError('The music catalogue is unavailable right now.')
                data = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise MusicError('The music catalogue is unavailable right now.') from exc
        if not isinstance(data, dict) or not data.get('success', True):
            raise MusicError('The music catalogue returned an unexpected response.')
        return data

    @staticmethod
    def _payload(data):
        """saavn.dev wraps results in 'data'; older builds return them flat."""
        body = data.get('data', data)
        if isinstance(body, dict):
            return body.get('results') or body.get('songs') or []
        if isinstance(body, list):
            return body
        return []

    def _track(self, item):
        videos = item.get('downloadUrl') or item.get('downloadUrls') or []
        best = None
        for entry in videos:
            if isinstance(entry, str):
                entry = {'url': entry, 'quality': str(_quality_of(entry))}
            url = entry.get('url') or entry.get('link')
            if not url or not str(url).startswith('http'):
                continue
            kbps = int(re.sub(r'\D', '', str(entry.get('quality') or '')) or 0) \
                or _quality_of(url)
            if best is None or kbps > best[0]:
                best = (kbps, url)
        try:
            duration = int(item.get('duration') or 0)
        except (TypeError, ValueError):
            duration = 0
        # Some builds report duration in milliseconds.
        if duration > 100000:
            duration //= 1000
        return {
            'id': str(item.get('id') or ''),
            'title': clean_title(item.get('name') or item.get('title')),
            'artist': _artist(item),
            'duration': duration,
            'album': html.unescape((item.get('album') or {}).get('name')
                                   if isinstance(item.get('album'), dict)
                                   else item.get('album') or ''),
            'year': str(item.get('year') or ''),
            'play_count': item.get('playCount'),
            'link': item.get('url') or 'https://www.jiosaavn.com',
            'thumbnail': self._image(item),
            'encrypted_url': None,
            'quality': best[0] if best else 0,
            'source': 'saavnapi',
            'stream_url': best[1] if best else None,
            'stream_format': 'M4A',
        }

    @staticmethod
    def _image(item):
        image = item.get('image')
        if isinstance(image, list):
            image = image[-1] if image else ''
            if isinstance(image, dict):
                image = image.get('url') or image.get('link') or ''
        if isinstance(image, dict):
            image = image.get('url') or image.get('link') or ''
        return str(image or '').replace('150x150', '500x500')

    # -- search ------------------------------------------------------------
    async def search(self, query, limit=5, strict=False):
        query = (query or '').strip()
        if not query or len(query) > 300:
            raise MusicError('Enter a song or artist name (up to 300 characters).')
        key = ('search', query.casefold(), limit)
        cached = self.cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        data = await self._get(f'/api/search/songs?query={quote(query)}&limit={max(limit, 5)}')
        tracks = [self._track(item) for item in self._payload(data)
                  if isinstance(item, dict) and item.get('id')]
        tracks = [t for t in tracks if t['id']]
        if len(self.cache) >= 100:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = (time.monotonic() + 300, tracks[:limit])
        return tracks[:limit]

    # -- resolve -----------------------------------------------------------
    async def resolve(self, query):
        if query.startswith('track:'):
            song_id = query[6:]
            if not re.fullmatch(r'[\w-]{1,40}', song_id):
                raise MusicError('Invalid song ID.')
            data = await self._get(f'/api/songs/{song_id}')
            results = self._payload(data)
            if not results:
                raise MusicError('No matching song found. Try another result.')
            track = self._track(results[0])
            if not track.get('stream_url'):
                raise MusicError('This track has no available audio stream.')
            return track
        matches = await self.search(query, 5)
        if not matches:
            raise MusicError(f'No song matched “{query[:60]}”.')
        # Refine to get the full download URL list.
        return await self.resolve('track:' + matches[0]['id'])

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
            except MusicError:
                if attempt == 1:
                    raise
                await asyncio.sleep(1)
        raise MusicError('Audio download failed. Please try again.')

    async def _download_once(self, track):
        song_id = str(track.get('id') or '')
        if not re.fullmatch(r'[\w-]{1,40}', song_id):
            raise MusicError('The catalogue returned an invalid song ID.')

        stream_url = track.get('stream_url')
        if not stream_url:
            fresh = await self.resolve('track:' + song_id)
            stream_url = fresh.get('stream_url')
        if not stream_url:
            raise MusicError('This track has no available audio stream.')

        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f'saavn_{song_id}_{track.get("quality") or 0}.m4a'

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
                    ctype = response.headers.get('Content-Type', '')
                    if not any(t in ctype for t in ('audio/', 'video/', 'octet-stream')):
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
        try:
            await self.search('test', 1)
            return self.base_url
        except Exception:
            return None
