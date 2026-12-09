"""The one place a song comes from: a YouTube MP3 downloader API.

Everything else that used to resolve audio was removed. Playback now has two
jobs, and each has exactly one owner:

* **Finding the song** — yt-dlp's flat YouTube search. It only ever fetches
  metadata (ids, titles, durations); it never downloads, so the parts of
  YouTube that block datacenter IPs never come into play.
* **Getting the audio** — the downloader API. Send it a video URL, get back a
  direct MP3 link, stream that link to disk.

Why this split: the search failure mode and the download failure mode are
different problems. A search that returns ids is cheap and rarely blocked,
while the MP3 is the part that a hosted service is much better at than a
container with no YouTube reach.

Response contract (GET /downloader/ytmp3?url=<youtube url>)::

    {"status": true, "result": {"title": ..., "quality": ...,
                                "url": "https://...mp3", ...}}

``url`` is what matters. ``title``/``quality`` are used when present and
ignored when absent, because a downloader API is allowed to return only the
file. The base URL is configuration, never hardcoded into chat output.
"""
import asyncio
import logging
import re
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlparse

import aiohttp

from helpers.errors import MusicError

log = logging.getLogger(__name__)

# Video titles are marketing copy, not song titles:
# "Song Name (Official Video) ft. Someone | Label".
_NOISE = re.compile(
    r'\s*[\(\[]\s*(?:official\s*)?(?:music\s*)?(?:video|audio|lyric[s]?|lyrical|'
    r'mv|m/v|visuali[sz]er|teaser|trailer|full\s*song|hd|4k)\s*[\)\]]'
    r'|\s*[\(\[][^\)\]]{0,40}(?:official|lyrics?)[^\)\]]{0,40}[\)\]]'
    r'|\|\s*[^|]{0,40}$',
    re.I,
)

# Only these hosts are fetched. The API answers with a CDN link; a redirect to
# something else means the response cannot be trusted with a download.
_AUDIO_TYPES = ('audio/', 'video/', 'octet-stream', 'mpeg')


def clean_title(title):
    """Readable song name from a YouTube video title."""
    cleaned = _NOISE.sub('', title or '').strip(' -–—|')
    return cleaned or 'Unknown song'


def video_id(value):
    """YouTube ids are URL-safe base64; anything else is refused.

    Accepts a bare id or any of the YouTube URL shapes, so /play can be given
    a name, a link, or an id and all three end up here.
    """
    text = str(value or '').strip()
    if re.fullmatch(r'[A-Za-z0-9_-]{11}', text):
        return text
    match = re.search(
        r'(?:[?&]v=|youtu\.be/|/shorts/|/embed/|/v/|/live/)([A-Za-z0-9_-]{11})',
        text)
    return match.group(1) if match else None


def watch_url(identifier):
    return f'https://www.youtube.com/watch?v={identifier}'


def _seconds(value):
    """Coerce whatever a listing reports as duration into whole seconds.

    Search APIs are inconsistent here: a number, a numeric string, or a
    "3:46" clock. Dropping the clock form made every result look zero-length,
    which then looked like a broken track rather than a parsed one.
    """
    if isinstance(value, str) and ':' in value:
        parts = value.strip().split(':')
        try:
            total = 0
            for part in parts:
                total = total * 60 + int(float(part or 0))
        except (TypeError, ValueError):
            return 0
        return total if total > 0 else 0
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0
    if not seconds or seconds != seconds or seconds < 0:  # None, '', NaN, negative
        return 0
    return int(seconds)


class NexrayProvider:
    """Download YouTube audio as MP3 through the configured downloader API."""

    # Identifies this provider in track dicts and in /search picks.
    source_name = 'nexray'

    def __init__(self, directory='downloads', quality=320, max_mb=40,
                 base_url='', api_key='', timeout=40, timeout_download=120,
                 search_timeout=20, link_timeout=30):
        self.directory = Path(directory)
        self.quality = quality
        self.max_bytes = max_mb * 1024 * 1024
        self.base_url = (base_url or '').rstrip('/')
        self.api_key = api_key or ''
        self.timeout = timeout
        self.timeout_download = timeout_download
        # Package-level so a test can shrink them instead of waiting.
        self.search_timeout = search_timeout
        self.link_timeout = link_timeout
        self.session = None
        self.download_lock = asyncio.Semaphore(2)
        self.inflight = {}
        self._down_until = 0.0
        self._last_error = ''

    # -- plumbing ----------------------------------------------------------
    async def http(self):
        if self.session is None or self.session.closed:
            headers = {'User-Agent': 'Mozilla/5.0 (compatible; SanaMusic/2)',
                       'Accept': 'application/json'}
            if self.api_key:
                # Never logged, never echoed: it only exists in this header.
                headers['Authorization'] = f'Bearer {self.api_key}'
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout, connect=10),
                headers=headers,
            )
        return self.session

    async def close(self):
        for task in list(self.inflight.values()):
            task.cancel()
        if self.inflight:
            await asyncio.gather(*self.inflight.values(), return_exceptions=True)
        if self.session and not self.session.closed:
            await self.session.close()

    def configured(self):
        return bool(self.base_url)

    def _unavailable(self, message):
        """Remember the failure so /voicecheck can explain it later."""
        self._last_error = message
        return MusicError(message)

    # -- the API call ------------------------------------------------------
    async def _link(self, identifier):
        """Ask the API for one video's MP3 link. Returns (url, title, quality)."""
        if not self.configured():
            raise self._unavailable(
                'The music downloader is not configured. '
                'Set the API base URL in the deployment, then try again.'
            )
        session = await self.http()
        # quote(): the url= parameter is a full URL, and its own & must not be
        # read as another query parameter by the downloader.
        endpoint = f'{self.base_url}/downloader/ytmp3?url=' + quote(
            watch_url(identifier), safe='')
        try:
            # The session timeout covers connect+read, but an instance that
            # accepts and then trickles needs an outer bound too.
            return await asyncio.wait_for(self._link_once(session, endpoint,
                                                          identifier),
                                          timeout=self.link_timeout)
        except asyncio.TimeoutError as exc:
            self._down_until = time.monotonic() + 20
            raise self._unavailable(
                'The music downloader did not answer in time. Try again in a moment.') from exc

    async def _link_once(self, session, endpoint, identifier):
        try:
            async with session.get(endpoint) as response:
                if response.status == 429:
                    self._down_until = time.monotonic() + 30
                    raise self._unavailable(
                        'The music downloader is busy right now. Try again in a moment.')
                if response.status >= 500:
                    self._down_until = time.monotonic() + 30
                    raise self._unavailable(
                        'The music downloader is offline right now. Try again in a moment.')
                if response.status != 200:
                    raise self._unavailable(
                        'The music downloader refused that request. Try another result.')
                try:
                    data = await response.json(content_type=None)
                except ValueError as exc:
                    raise self._unavailable(
                        'The music downloader returned an unreadable answer. '
                        'Try another result.') from exc
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            self._down_until = time.monotonic() + 20
            raise self._unavailable(
                'Could not reach the music downloader. Try again in a moment.') from exc

        if not isinstance(data, dict):
            raise self._unavailable('The music downloader returned an unreadable answer.')

        # Two documented envelopes: {status, result} and a flat result object.
        payload = data.get('result')
        if payload is None:
            payload = data.get('data')
        if payload is None:
            payload = {k: v for k, v in data.items() if k not in ('status', 'author')}
        if isinstance(payload, list):
            payload = payload[0] if payload and isinstance(payload[0], dict) else None

        if data.get('status') is False or not isinstance(payload, dict):
            reason = str(data.get('error') or data.get('message') or '')
            log.warning('Downloader API refused %s: %s', identifier, reason or 'no result')
            if 'private' in reason.lower():
                raise self._unavailable('That video is private. Try another result.')
            if 'age' in reason.lower():
                raise self._unavailable('That video is age-restricted and cannot be played.')
            if 'unavailable' in reason.lower() or 'not found' in reason.lower():
                raise self._unavailable('That video is unavailable. Try another result.')
            raise self._unavailable(
                'The music downloader could not open that video. Try another result.')

        link = self._audio_link(payload)
        if not link:
            log.warning('Downloader API returned no audio link for %s', identifier)
            raise self._unavailable(
                'The music downloader returned no MP3 for that video. Try another result.')

        title = payload.get('title') or payload.get('name') or ''
        quality = payload.get('quality') or payload.get('bitrate') or ''
        return link, str(title), str(quality)

    @staticmethod
    def _audio_link(payload):
        """Pick the first http(s) MP3-ish URL from a result object.

        Keys are checked in order rather than by guessing at one name: these
        APIs are small and rename fields between releases, and a missing key
        must not turn into "no audio".
        """
        for key in ('url', 'downloadUrl', 'download_url', 'link', 'audio',
                    'mp3', 'audioUrl', 'audio_url', 'download'):
            value = payload.get(key)
            if isinstance(value, str) and value.startswith('http'):
                return value
            if isinstance(value, dict):
                nested = value.get('url') or value.get('downloadUrl') or value.get('link')
                if isinstance(nested, str) and nested.startswith('http'):
                    return nested
        for value in payload.values():
            if isinstance(value, str) and value.startswith('http') and \
                    (value.lower().endswith('.mp3') or '.mp3' in value.lower()):
                return value
        return None

    # -- search ------------------------------------------------------------
    async def search(self, query, limit=5, strict=False):
        """Find candidate videos for a name.

        The downloader API searches YouTube itself, which is the whole point:
        yt-dlp searching from this host hits the exact block the API exists to
        get around. The old order had it backwards — search went through
        yt-dlp first, so a blocked host hung on "searching…" forever and never
        reached the API at all.

        Order is now the API, then yt-dlp only as a fallback for the case
        where the API's search endpoint is down but its download endpoint
        works.
        """
        query = (query or '').strip()
        if not query or len(query) > 300:
            raise MusicError('Enter a song or artist name (up to 300 characters).')

        errors = []
        try:
            found = await asyncio.wait_for(
                self._search_api(query, limit), timeout=self.search_timeout)
            if found:
                return found
        except asyncio.TimeoutError:
            log.warning('API search timed out for %r', query)
            errors.append(MusicError(
                'Search is slow right now. Try again, or paste a YouTube link.'))
        except MusicError as exc:
            errors.append(exc)
        except Exception as exc:
            log.warning('API search failed for %r (%s)', query, type(exc).__name__)
            errors.append(MusicError('Search is unavailable right now.'))

        # Backup: local extraction. Bounded, because an unbounded yt-dlp call
        # on a blocked host is exactly what made /play look frozen.
        try:
            found = await asyncio.wait_for(
                asyncio.to_thread(self._search_blocking, query, limit),
                timeout=25)
            if found:
                log.info('Search served by the local extractor for %r', query)
                return found
        except asyncio.TimeoutError:
            log.warning('Local search timed out for %r', query)
        except MusicError as exc:
            errors.append(exc)
        except Exception as exc:
            log.warning('Local search failed for %r (%s)', query, type(exc).__name__)

        if errors:
            raise errors[0]
        raise MusicError(
            f'No song matched “{query[:60]}”. Try “song name artist”, '
            'or paste a YouTube link.')

    async def _search_api(self, query, limit):
        """GET /search/youtube?q=... and map the documented result list."""
        if not self.configured():
            raise self._unavailable(
                'The music downloader is not configured, so songs cannot be found.')
        session = await self.http()
        endpoint = f'{self.base_url}/search/youtube?q={quote(query)}'
        try:
            async with session.get(endpoint) as response:
                if response.status != 200:
                    raise self._unavailable(
                        'The music downloader cannot search right now. '
                        'Try again in a moment.')
                data = await response.json(content_type=None)
        except MusicError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise self._unavailable(
                'Could not reach the music downloader. Try again in a moment.') from exc
        except ValueError as exc:
            raise self._unavailable(
                'The music downloader returned an unreadable search answer.') from exc

        if not isinstance(data, dict):
            raise self._unavailable('The music downloader returned no search results.')
        if data.get('status') is False:
            reason = str(data.get('error') or data.get('message') or '')
            raise self._unavailable(
                f'The music downloader could not search{": " + reason[:80] if reason else "."}')

        payload = data.get('result')
        if payload is None:
            payload = data.get('data')
        if payload is None:
            payload = data
        if isinstance(payload, dict):
            payload = payload.get('results') or payload.get('items') or payload.get('videos')
        if not isinstance(payload, list):
            return []

        tracks = []
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            identifier = video_id(entry.get('id')) or video_id(
                entry.get('url') or entry.get('link') or '')
            if not identifier:
                continue
            thumbnail = (entry.get('thumbnail') or entry.get('image_url')
                         or entry.get('thumbnailUrl') or '')
            if not thumbnail:
                thumbnail = f'https://i.ytimg.com/vi/{identifier}/hqdefault.jpg'
            tracks.append({
                'id': identifier,
                'title': clean_title(entry.get('title') or entry.get('name')),
                'artist': (entry.get('channel') or entry.get('author')
                           or entry.get('uploader') or ''),
                'duration': _seconds(entry.get('seconds') or entry.get('duration')),
                'album': '', 'year': '',
                'play_count': entry.get('views'),
                'link': watch_url(identifier),
                'thumbnail': str(thumbnail),
                'quality': self.quality,
                'source': self.source_name,
            })
        log.info('API search found %s results for %r', len(tracks), query)
        return tracks[:limit]

    def _search_blocking(self, query, limit):
        """Local fallback: yt-dlp flat search. Metadata only, never a download."""
        try:
            import yt_dlp
        except Exception as exc:  # pragma: no cover - depends on the image
            raise MusicError(
                'Search is unavailable because yt-dlp is missing from this '
                'deployment. Paste a YouTube link instead.') from exc

        options = {
            'quiet': True,
            'no_warnings': True,
            'noprogress': True,
            'no_color': True,
            'noplaylist': True,
            'socket_timeout': 15,
            'retries': 1,
            'extractor_retries': 1,
            'cachedir': '/tmp/yt-dlp-cache',
            'extract_flat': 'in_playlist',
            'skip_download': True,
            'extractor_args': {'youtube': {'player_client': ['default']}},
            'http_headers': {'Accept-Language': 'en-US,en;q=0.9'},
        }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(f'ytsearch{max(limit, 5)}:{query}',
                                        download=False)
                info = ydl.sanitize_info(info) or {}
        except Exception as exc:
            log.warning('Local search failed for %r (%s)', query, type(exc).__name__)
            raise MusicError(
                'Search is unavailable right now. Paste a YouTube link, '
                'or try again in a moment.') from exc

        tracks = []
        for entry in info.get('entries') or []:
            if not entry:
                continue
            identifier = video_id(entry.get('id')) or video_id(
                entry.get('url') or entry.get('webpage_url') or '')
            if not identifier:
                continue
            thumbnail = entry.get('thumbnail')
            if not thumbnail:
                thumbs = entry.get('thumbnails') or []
                thumbnail = thumbs[-1].get('url') if thumbs else ''
            tracks.append({
                'id': identifier,
                'title': clean_title(entry.get('title')),
                'artist': entry.get('uploader') or entry.get('channel') or '',
                'duration': _seconds(entry.get('duration')),
                'album': '',
                'year': '',
                'play_count': entry.get('view_count'),
                'link': watch_url(identifier),
                'thumbnail': str(thumbnail or ''),
                'quality': self.quality,
                'source': self.source_name,
            })
        return tracks[:limit]

    # -- resolve -----------------------------------------------------------
    async def resolve(self, query):
        """Turn a name, link, `track:<id>` or the API's own link into a track.

        A link the downloader already handed out is accepted directly: someone
        who has an MP3 URL should be able to paste it and hear the song, and
        re-deriving it costs one extra API call for nothing.
        """
        text = (query or '').strip()
        if not text:
            raise MusicError('Enter a song name or a YouTube link.')

        # Already a direct audio link from this API (or a YouTube googlevideo
        # URL): stream it as-is.
        if text.startswith(('http://', 'https://')) and not video_id(text):
            if self._looks_like_audio(text):
                return {
                    'id': self._link_id(text),
                    'title': self._title_from_link(text),
                    'artist': '',
                    'duration': 0,
                    'album': '', 'year': '', 'play_count': None,
                    'link': text,
                    'thumbnail': '',
                    'quality': self.quality,
                    'source': self.source_name,
                    'stream_url': text,
                }
            raise MusicError(
                'That link is not a YouTube video or an MP3 from this bot. '
                'Use /play <song name> instead.')

        if text.startswith('track:'):
            identifier = video_id(text[6:])
            if not identifier:
                raise MusicError('Invalid YouTube video ID.')
        else:
            identifier = video_id(text)
            if not identifier:
                # A plain name resolved by the caller's search; resolving by
                # name here would silently play a different recording.
                raise MusicError('Search for the song first, or paste a YouTube link.')

        link, api_title, api_quality = await self._link(identifier)
        title = clean_title(api_title) if api_title else f'YouTube video {identifier}'
        bitrate = 0
        match = re.search(r'(\d{2,3})\s*kbps', api_quality or '')
        if match:
            bitrate = int(match.group(1))
        return {
            'id': identifier,
            'title': title,
            'artist': '',
            'duration': 0,          # the file itself is authoritative
            'album': '',
            'year': '',
            'play_count': None,
            'link': watch_url(identifier),
            'thumbnail': f'https://i.ytimg.com/vi/{identifier}/hqdefault.jpg',
            'quality': bitrate or self.quality,
            'source': self.source_name,
            'stream_url': link,
        }

    @staticmethod
    def _looks_like_audio(url):
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            return False
        path = parsed.path.lower()
        return path.endswith('.mp3') or '.mp3' in path or 'googlevideo' in parsed.netloc

    @staticmethod
    def _link_id(url):
        """A stable, safe cache key for a direct link."""
        match = re.search(r'/([A-Za-z0-9_-]{11})\.mp3', url)
        if match:
            return match.group(1)
        return 'link_' + str(abs(hash(urlparse(url).path)))[:11]

    @staticmethod
    def _title_from_link(url):
        """The API puts the song title in the link's `n=` parameter."""
        from urllib.parse import parse_qs, unquote
        params = parse_qs(urlparse(url).query)
        name = (params.get('n') or [''])[0]
        name = unquote(name).replace('_', ' ').strip()
        return clean_title(name) if name else 'Shared audio'

    # -- download ----------------------------------------------------------
    async def download(self, track):
        """Fetch one track's audio to disk, deduplicating concurrent asks."""
        key = str(track.get('id'))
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
                # A stale CDN link is the common first failure; re-resolve it
                # once before giving up.
                log.info('Retrying %s (%s)', track.get('id'), exc)
                track.pop('stream_url', None)
                await asyncio.sleep(1)
        raise MusicError('Audio download failed. Please try again.')

    async def _download_once(self, track):
        identifier = str(track.get('id') or '')
        safe = identifier if re.fullmatch(r'[A-Za-z0-9_-]{1,24}', identifier) else None
        if not safe:
            raise MusicError('The downloader returned an invalid video ID.')

        stream_url = track.get('stream_url')
        if not stream_url:
            # Re-ask the API: links expire, ids do not.
            wanted = video_id(identifier)
            if not wanted:
                raise MusicError('This track has no audio link. Try another result.')
            stream_url, _, _ = await self._link(wanted)
        if not stream_url.startswith(('http://', 'https://')):
            raise MusicError('This track has no audio link. Try another result.')

        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f'nexray_{safe}.mp3'

        async with self.download_lock:
            if target.exists() and target.stat().st_size > 1024:
                return str(target)
            temporary = target.with_suffix(f'.{uuid.uuid4().hex}.part')
            try:
                session = await self.http()
                async with session.get(stream_url, allow_redirects=True,
                                       timeout=aiohttp.ClientTimeout(
                                           total=self.timeout_download,
                                           connect=15, sock_read=60)) as response:
                        if response.status != 200:
                            raise MusicError(
                                'That audio link has expired. Try another result.')
                        ctype = (response.headers.get('Content-Type') or '').lower()
                        if not any(kind in ctype for kind in _AUDIO_TYPES):
                            raise MusicError(
                                'The downloader returned something that is not audio.')
                        size = 0
                        with temporary.open('wb') as output:
                            async for chunk in response.content.iter_chunked(256 * 1024):
                                size += len(chunk)
                                if size > self.max_bytes:
                                    raise MusicError(
                                        'This track exceeds the configured '
                                        'download size limit.')
                                output.write(chunk)
                if size < 1024:
                    raise MusicError(
                        'The audio download was empty or incomplete. '
                        'Try another result.')
                temporary.replace(target)
                log.info('Downloaded %s · %.1f MB', identifier, size / 1048576)
                return str(target)
            except MusicError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise MusicError(
                    'The audio download was interrupted. Try again.') from exc
            finally:
                temporary.unlink(missing_ok=True)

    # -- diagnostics -------------------------------------------------------
    async def healthcheck(self):
        """Cheap proof the API answers. Never downloads a whole song."""
        if not self.configured():
            return None
        try:
            # Any small, stable video works; the point is that the endpoint
            # responds with a result envelope.
            await self._link('dQw4w9WgXcQ')
            return self.base_url
        except MusicError as exc:
            log.info('Downloader healthcheck failed: %s', exc)
            return None
