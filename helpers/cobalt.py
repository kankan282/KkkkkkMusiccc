"""YouTube through cobalt (github.com/imputnet/cobalt), a hosted API.

cobalt is the largest open-source media downloader: 47k+ stars, AGPL, and a
documented JSON API. It exists for exactly the problem this bot kept hitting
— YouTube refusing to serve a datacenter IP. The instance does the extracting
and hands back a file, so nothing about YouTube lives in this process.

Request (POST /, from docs/api.md and api/src/processing/schema.js):

    {"url": "...", "downloadMode": "audio",
     "audioFormat": "mp3", "audioBitrate": "320", "filenameStyle": "basic"}

Response statuses: tunnel | redirect | local-processing | picker | error.
Only the first three carry a downloadable URL; everything else is reported.

Some instances require an API key (``Authorization: Api-Key ...``), so one can
be supplied through config when a deployment has its own instance.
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

# Community instances. The project's own hosted instance (api.cobalt.tools)
# explicitly forbids third-party use, so it is not in this list.
DEFAULT_INSTANCES = (
    'https://cobalt-api.kwiatekmiki.com',
    'https://cobalt-api.kwiatekmiki.com/api',
    'https://api.cobalt.best',
    'https://cobalt-api.meowing.de',
    'https://cobalt.255x.ru',
    'https://cobalt-api.reallyaweso.me',
    'https://co.wuk.sh',
)

_NOISE = re.compile(r'\s*[\(\[]\s*(?:official\s*)?(?:music\s*)?'
                    r'(?:video|audio|lyric[s]?|lyrical|mv|m/v|visuali[sz]er)\s*[\)\]]', re.I)


def clean_title(title):
    cleaned = _NOISE.sub('', title or '').strip(' -–—|')
    return cleaned or 'Unknown song'


def video_id_of(url):
    match = re.search(r'(?:[?&]v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})',
                      str(url or ''))
    return match.group(1) if match else None


class CobaltProvider:
    """Download YouTube audio through a cobalt API instance."""

    source_name = 'cobalt'

    def __init__(self, directory='downloads', quality=320, max_mb=40,
                 instances=None, api_key='', timeout=25):
        self.directory = Path(directory)
        self.quality = quality
        self.max_bytes = max_mb * 1024 * 1024
        self.instances = list(instances or DEFAULT_INSTANCES)
        self.api_key = api_key or ''
        self.timeout = timeout
        self.session = None
        self.cache = {}
        self.download_lock = asyncio.Semaphore(2)
        self.inflight = {}
        self.down_until = {}

    # -- plumbing ----------------------------------------------------------
    async def http(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout, connect=10),
                headers={'User-Agent': 'SanaMusic/2',
                         'Accept': 'application/json',
                         'Content-Type': 'application/json'},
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
        return live or list(self.instances)

    def _mark_down(self, instance, seconds=180):
        self.down_until[instance] = time.monotonic() + seconds
        log.warning('cobalt instance %s unavailable for %ss', instance, seconds)

    def _headers(self):
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        if self.api_key:
            headers['Authorization'] = f'Api-Key {self.api_key}'
        return headers

    async def _request_file(self, video_id):
        """Ask cobalt for one audio file. Returns (url, filename, instance)."""
        session = await self.http()
        payload = {
            'url': f'https://www.youtube.com/watch?v={video_id}',
            'downloadMode': 'audio',
            'audioFormat': 'mp3',
            # 320 is the top of cobalt's enum; a lower setting would cap quality.
            'audioBitrate': '320',
            'filenameStyle': 'basic',
        }
        errors = []
        for instance in self._live_instances():
            endpoint = instance.rstrip('/') + '/'
            try:
                async with session.post(endpoint, json=payload,
                                        headers=self._headers()) as response:
                    if response.status == 429 or response.status >= 500:
                        self._mark_down(instance, 300)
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

            status = data.get('status')
            if status in ('tunnel', 'redirect'):
                url = data.get('url')
                if url and str(url).startswith('http'):
                    return url, data.get('filename') or '', instance
                errors.append(f'{instance}: no url')
                continue
            if status == 'local-processing':
                # Newer cobalt streams through a tunnel list instead of a
                # direct url; the first audio tunnel is the file we want.
                for url in data.get('tunnel') or []:
                    if url and str(url).startswith('http'):
                        name = (data.get('output') or {}).get('filename') or ''
                        return url, name, instance
                errors.append(f'{instance}: no tunnel url')
                continue
            if status == 'picker':
                errors.append(f'{instance}: picker response')
                continue
            # status == 'error' (or unknown): the instance is alive, the video
            # is the problem. Do not mark the instance down.
            code = (data.get('error') or {}).get('code') if isinstance(
                data.get('error'), dict) else data.get('error')
            errors.append(f'{instance}: {code or "error"}')

        log.warning('Every cobalt instance failed for %s (%s)',
                    video_id, '; '.join(str(e) for e in errors[:3]))
        raise MusicError('YouTube is not reachable right now. Try again in a moment.')

    # -- search ------------------------------------------------------------
    async def search(self, query, limit=5, strict=False):
        """cobalt has no search endpoint, so ids come from YouTube search.

        That means this provider is used to *download* a known video, and the
        search itself is answered by whichever provider can do it (see
        helpers.api). Returning nothing here is deliberate: inventing ids
        would be worse than deferring.
        """
        return []

    # -- resolve -----------------------------------------------------------
    async def resolve(self, query):
        if query.startswith('track:'):
            video_id = query[6:]
        elif '://' in query:
            video_id = video_id_of(query)
        else:
            raise MusicError('cobalt needs an exact video; use /search to pick one.')
        if not video_id or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
            raise MusicError('Invalid YouTube video ID.')

        url, filename, instance = await self._request_file(video_id)
        title = Path(filename).stem if filename else video_id
        return {
            'id': video_id,
            'title': clean_title(title) if filename else f'YouTube video {video_id}',
            'artist': '',
            'duration': 0,          # cobalt reports none; the file has the truth
            'album': '',
            'year': '',
            'play_count': None,
            'link': f'https://www.youtube.com/watch?v={video_id}',
            'thumbnail': '',
            'encrypted_url': None,
            'quality': self.quality,
            'source': 'cobalt',
            'stream_url': url,
            'stream_format': 'MP3',
            'instance': instance,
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
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', str(track.get('id'))):
            raise MusicError('cobalt returned an invalid video ID.')

        stream_url = track.get('stream_url')
        if not stream_url:
            fresh = await self.resolve('track:' + track['id'])
            stream_url = fresh.get('stream_url')
        if not stream_url:
            raise MusicError('No audio stream is available for that video.')

        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f'cobalt_{track["id"]}.mp3'

        async with self.download_lock:
            if target.exists() and target.stat().st_size > 1024:
                return str(target)
            session = await self.http()
            import uuid
            temporary = target.with_suffix(f'.{uuid.uuid4().hex}.part')
            try:
                # The tunnel streams the file itself; a redirect goes to the
                # source CDN. Both are followed, and neither is assumed.
                async with session.get(stream_url, allow_redirects=True,
                                       headers={'Accept': '*/*'}) as response:
                    if response.status != 200:
                        raise MusicError('That audio stream is not available right now. '
                                         'Try another result.')
                    ctype = response.headers.get('Content-Type', '')
                    if not any(t in ctype for t in ('audio/', 'video/',
                                                    'octet-stream', 'mpeg')):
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
        """A working instance answers GET / with a short version string."""
        for instance in self._live_instances():
            try:
                async with (await self.http()).get(instance.rstrip('/') + '/',
                                                   headers={'Accept': 'application/json'}) as r:
                    if r.status == 200:
                        await r.json(content_type=None)
                        return instance
            except Exception:
                continue
        return None
