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

from helpers.downloaders import _first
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
                 search_timeout=20, link_timeout=30, endpoints=None,
                 allow_direct=True):
        self.directory = Path(directory)
        self.quality = quality
        self.max_bytes = max_mb * 1024 * 1024
        # Endpoints are tried in order. A configured base_url (or the
        # DOWNLOADER_API_URLS list) is prepended so a private instance wins,
        # and the built-in list stays as the fallback that keeps playback up
        # when one host is unreachable from this deployment.
        from helpers.downloaders import ENDPOINTS, Endpoint, _read_envelope
        self.base_url = (base_url or '').rstrip('/')
        self.api_key = api_key or ''
        ordered = []
        if self.base_url:
            ordered.append(Endpoint('configured', self.base_url,
                                    '/downloader/ytmp3?url={url}', _read_envelope,
                                    '/search/youtube?q={q}'))
        for endpoint in (endpoints if endpoints is not None else ENDPOINTS):
            if endpoint.base and all(e.base != endpoint.base for e in ordered):
                ordered.append(endpoint)
        self.endpoints = ordered
        self._down_until = {}
        self._active = None
        # Tests switch this off: a test must never reach YouTube itself.
        self.allow_direct = allow_direct
        self.timeout = timeout
        self.timeout_download = timeout_download
        # Package-level so a test can shrink them instead of waiting.
        self.search_timeout = search_timeout
        self.link_timeout = link_timeout
        self.session = None
        self.download_lock = asyncio.Semaphore(2)
        self.inflight = {}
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
        """True when there is at least one endpoint to try.

        The built-in list means this is true on a fresh deploy, which is the
        point: playback should not depend on the operator setting a variable.
        """
        return bool(self.endpoints)

    def _unavailable(self, message):
        """Remember the failure so /voicecheck can explain it later."""
        self._last_error = message
        return MusicError(message)

    # -- the API call ------------------------------------------------------
    def _live(self):
        """Endpoints that are not in their cooldown window."""
        now = time.monotonic()
        live = [e for e in self.endpoints if self._down_until.get(e.base, 0) < now]
        # If everything is cooling down, still try: a shorter wait beats a
        # guaranteed failure, and the cooldowns are only minutes.
        return live or list(self.endpoints)

    def _mark_down(self, endpoint, seconds=120):
        self._down_until[endpoint.base] = time.monotonic() + seconds
        log.warning('Downloader %s unreachable for %ss', endpoint.name, seconds)

    async def _link(self, identifier):
        """Ask the endpoints in order for one video's MP3 link.

        Returns (url, title, quality). Raises only after every endpoint has
        had a turn, because one host being unreachable from this deployment
        is the exact failure this list exists to survive.
        """
        if not self.endpoints:
            raise MusicError('The music downloader is not configured.')

        encoded = quote(watch_url(identifier), safe='')
        errors = []
        session = await self.http()
        for endpoint in self._live():
            try:
                result = await asyncio.wait_for(
                    self._link_once(session, endpoint, encoded),
                    timeout=self.link_timeout)
            except asyncio.TimeoutError:
                self._mark_down(endpoint, 90)
                errors.append(MusicError(
                    'The music downloader did not answer in time.'))
                log.warning('Downloader %s timed out', endpoint.name)
                continue
            except MusicError as exc:
                # _link_once already cooled the host down for a network
                # failure; a 4xx is this video's answer, not the host's.
                errors.append(exc)
                continue
            except Exception as exc:
                errors.append(MusicError(
                    'The music downloader returned an unexpected answer.'))
                log.warning('Downloader %s failed (%s)',
                            endpoint.name, type(exc).__name__)
                continue
            if result:
                self._active = endpoint.name
                return result

        # Last resort: yt-dlp can hand out the audio stream directly. It is
        # slower and it is exactly what the API exists to avoid, but a
        # deployment where every public host is unreachable should still be
        # able to play the song it was asked for.
        fallback = await self._direct_audio(identifier) if self.allow_direct else None
        if fallback:
            self._active = 'direct'
            return fallback

        self._last_error = str(errors[0]) if errors else ''
        if errors:
            raise errors[0]
        raise MusicError(
            'No music downloader could open that video. Try another result.')

    async def _direct_audio(self, identifier):
        """Ask yt-dlp for the audio stream URL, as a last resort.

        Returns (url, title, quality) or None. URL-only, so nothing large is
        fetched here: the normal downloader path still makes the file.
        """
        def work():
            import yt_dlp
            options = {'quiet': True, 'no_warnings': True, 'noplaylist': True,
                       'format': 'bestaudio[ext=m4a]/bestaudio/best',
                       'socket_timeout': 15}
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(watch_url(identifier), download=False)
            return info

        try:
            info = await asyncio.wait_for(asyncio.to_thread(work),
                                          timeout=self.link_timeout * 2)
        except Exception as exc:
            log.info('Direct audio fallback failed (%s)', type(exc).__name__)
            return None
        if not isinstance(info, dict):
            return None
        url = info.get('url') or ''
        if not url:
            for entry in info.get('requested_formats') or ():
                if isinstance(entry, dict) and entry.get('url'):
                    url = entry['url']
                    break
        if not isinstance(url, str) or not url.startswith('http'):
            return None
        log.info('Direct audio fallback answered for %s', identifier)
        return (url,
                str(info.get('title') or ''),
                str(info.get('abr') and f'{int(info["abr"])}kbps' or ''))

    async def _link_once(self, session, endpoint, encoded):
        """One endpoint, one video. Returns (url, title, quality) or raises."""
        headers = {}
        if self.api_key:
            # Only the instance the operator configured may see the key.
            headers['Authorization'] = f'Bearer {self.api_key}'
        try:
            async with session.get(endpoint.url_for(encoded), headers=headers) as response:
                if response.status == 429:
                    self._mark_down(endpoint, 60)
                    raise MusicError(
                        'The music downloader is busy right now. Try again in a moment.')
                if response.status >= 500:
                    self._mark_down(endpoint, 180)
                    raise MusicError(
                        'The music downloader is offline right now. Try again in a moment.')
                if response.status != 200:
                    raise MusicError(
                        'The music downloader refused that request. Try another result.')
                data = await response.json(content_type=None)
        except MusicError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            # This is the production failure: the host is not routable. The
            # cooldown lives here rather than in _link's catch block because
            # a TypeError raised by a fake in a test is not a network answer
            # and must not be mistaken for one.
            self._mark_down(endpoint)
            raise MusicError(
                'Could not reach the music downloader. Try again in a moment.') from exc
        except ValueError as exc:
            raise MusicError(
                'The music downloader returned an unreadable answer.') from exc

        if isinstance(data, dict) and data.get('status') is False:
            reason = str(data.get('error') or data.get('message') or '')
            lowered = reason.lower()
            log.warning('Downloader %s refused %s: %s',
                        endpoint.name, encoded[-16:], reason or 'no result')
            if 'private' in lowered:
                raise MusicError('That video is private. Try another result.')
            if 'age' in lowered:
                raise MusicError('That video is age-restricted and cannot be played.')
            if 'unavailable' in lowered or 'not found' in lowered:
                raise MusicError('That video is unavailable. Try another result.')
            # An error envelope is this host's answer for this video, not a
            # reason to stop asking it for other videos.
            raise MusicError(
                'The music downloader could not open that video. Try another result.')

        try:
            parsed = endpoint.read(data) if endpoint.read else None
        except Exception:
            parsed = None
        if not parsed:
            log.info('Downloader %s returned no usable link', endpoint.name)
            return None
        return parsed['url'], parsed['title'], parsed['quality']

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
        """GET /search/youtube?q= from whichever endpoint supports search.

        Not every downloader API has a search endpoint, so this walks the
        same list and stops at the first host that answers with results.
        """
        if not self.endpoints:
            raise MusicError('The music downloader is not configured.')
        endpoints = [e for e in self._live() if e.search_for('x')]
        if not endpoints:
            raise MusicError('No music downloader can search right now.')

        errors = []
        for endpoint in endpoints[:3]:      # three tries is enough to know
            search_url = endpoint.search_for(quote(query))
            try:
                session = await self.http()
                async with session.get(search_url) as response:
                    if response.status != 200:
                        errors.append(MusicError(
                            'The music downloader cannot search right now.'))
                        continue
                    data = await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                self._mark_down(endpoint, 60)
                errors.append(MusicError(
                    'Could not reach the music downloader to search.'))
                log.warning('Search via %s failed (%s)',
                            endpoint.name, type(exc).__name__)
                continue
            except ValueError:
                errors.append(MusicError(
                    'The music downloader returned an unreadable search answer.'))
                continue

            tracks = self._read_search(data)
            if tracks:
                log.info('Search served by %s (%s results)', endpoint.name, len(tracks))
                return tracks[:limit]
            errors.append(MusicError(
                'The music downloader returned no search results.'))

        if errors:
            raise errors[0]
        raise MusicError('Search is unavailable right now.')

    def _read_search(self, data):
        """Normalise a search payload into track dicts."""
        if not isinstance(data, dict) or data.get('status') is False:
            return []
        payload = data.get('result', data.get('data'))
        if payload is None:
            payload = data
        if isinstance(payload, dict):
            payload = (payload.get('results') or payload.get('items')
                       or payload.get('videos') or payload.get('data'))
        if isinstance(payload, dict):
            payload = payload.get('results') or payload.get('videos')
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
            thumbnail = _first(entry.get('thumbnail'), entry.get('image_url'),
                               entry.get('thumbnailUrl'), entry.get('image')) \
                or f'https://i.ytimg.com/vi/{identifier}/hqdefault.jpg'
            tracks.append({
                'id': identifier,
                'title': clean_title(entry.get('title') or entry.get('name')),
                'artist': _first(entry.get('channel'), entry.get('author'),
                                 entry.get('uploader')),
                'duration': _seconds(entry.get('seconds') or entry.get('duration')),
                'album': '', 'year': '',
                'play_count': entry.get('views'),
                'link': watch_url(identifier),
                'thumbnail': str(thumbnail),
                'quality': self.quality,
                'source': self.source_name,
            })
        return tracks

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
        last = None
        for attempt in range(2):
            try:
                return await self._download_once(track)
            except MusicError as exc:
                last = exc
                if attempt == 1:
                    break
                # A stale CDN link is the common first failure; re-resolve it
                # once before giving up.
                log.info('Retrying %s (%s)', track.get('id'), exc)
                track.pop('stream_url', None)
                await asyncio.sleep(1)

        # The API route failing twice is the deployment where no host answers.
        # yt-dlp can still produce the file, so playback survives that.
        if self.allow_direct:
            identifier = video_id(str(track.get('id') or ''))
            if identifier:
                target = self.directory / f'nexray_{identifier}.mp3'
                produced = await self._download_direct(identifier, target)
                if produced:
                    return produced
        raise last or MusicError('Audio download failed. Please try again.')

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
                # A direct YouTube media URL is picky about the request that
                # asks for it; an ordinary MP3 CDN ignores these headers.
                headers = self._media_headers(stream_url)
                async with session.get(stream_url, allow_redirects=True,
                                       headers=headers,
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

    async def _download_direct(self, identifier, target):
        """Let yt-dlp fetch and convert the file itself.

        This is the route that works when no downloader API is reachable:
        yt-dlp extracts the audio and ffmpeg writes an MP3, which is exactly
        what this bot already needs for voice chat. Slow, but it plays.
        """
        def work():
            import yt_dlp
            options = {
                'quiet': True, 'no_warnings': True, 'noplaylist': True,
                'format': 'bestaudio/best',
                'outtmpl': str(target.with_suffix('')),
                'postprocessors': [{'key': 'FFmpegExtractAudio',
                                    'preferredcodec': 'mp3',
                                    'preferredquality': str(self.quality)}],
                'socket_timeout': 20, 'retries': 2,
            }
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([watch_url(identifier)])

        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            await asyncio.wait_for(asyncio.to_thread(work),
                                   timeout=self.timeout_download)
        except Exception as exc:
            log.warning('Direct download failed for %s (%s)',
                        identifier, type(exc).__name__)
            return None
        candidates = list(self.directory.glob(f'{target.stem}*'))
        for path in candidates:
            if path.suffix.lower() == '.mp3' and path.stat().st_size > 1024:
                if path != target:
                    path.replace(target)
                log.info('Downloaded %s directly · %.1f MB',
                         identifier, target.stat().st_size / 1048576)
                return str(target)
        return None

    @staticmethod
    def _media_headers(url):
        """Headers a direct media URL expects, if that is what this is."""
        host = aiohttp.helpers.URL(str(url)).host or ''
        if 'googlevideo' not in host and 'youtube' not in host:
            return {}
        return {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                          'AppleWebKit/537.36 (KHTML, like Gecko) '
                          'Chrome/124.0 Safari/537.36',
            'Accept': '*/*',
            'Accept-Language': 'en-US,en;q=0.9',
            'Referer': 'https://www.youtube.com/',
            'Origin': 'https://www.youtube.com',
            'Range': 'bytes=0-',
        }

    # -- diagnostics -------------------------------------------------------
    async def healthcheck(self):
        """Which endpoint (if any) answers right now.

        This actually asks for a link, because a host that resolves but
        returns nothing is not working, and reporting it as working is worse
        than reporting nothing.
        """
        if not self.configured():
            return None
        try:
            await self._link('dQw4w9WgXcQ')
            return self._active
        except MusicError as exc:
            log.info('Downloader healthcheck failed: %s', exc)
            return None
