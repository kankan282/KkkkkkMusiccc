"""Where a song comes from, and how a request becomes a playable file.

There is exactly one audio source: the YouTube MP3 downloader API in
``helpers/nexray``. It searches through yt-dlp's flat YouTube search and
downloads through the API, which is what makes playback work from a host that
YouTube refuses to serve directly.

The previous design had five providers (JioSaavn locally, saavn.dev, Piped,
cobalt and yt-dlp) chained together. Every one of them could fail in its own
way, and in practice the request died at whichever one was tried last. One
source with one failure message is easier to operate and honest about what it
can do.
"""
import asyncio
import logging
import re

from config import Config
from helpers.errors import MusicError
from helpers.downloaders import parse_endpoints
from helpers.nexray import NexrayProvider, video_id

log = logging.getLogger(__name__)

_probe_audio = None


def _load_probe():
    """The ffprobe wrapper, imported on first use."""
    from helpers.media import probe_audio
    return probe_audio


# Kept for /voicecheck and the scripts: there is one mode now.
MODE = 'nexray'

_provider = None
_disabled = False


def disable():
    """Turn the network-dependent provider off for this process (tests)."""
    global _disabled
    _disabled = True


def provider():
    """Build the downloader client lazily.

    A broken import must not stop the bot from starting: the error is logged,
    ``None`` is returned, and callers report a clear message.
    """
    global _provider
    if _disabled:
        return None
    if _provider is None:
        try:
            override = getattr(Config, 'DOWNLOADER_API_URLS', '') or ''
            endpoints = parse_endpoints(override) if override else None
            _provider = NexrayProvider(
                directory='downloads',
                quality=Config.MUSIC_QUALITY,
                max_mb=Config.MAX_DOWNLOAD_MB,
                base_url=getattr(Config, 'DOWNLOADER_API_URL', '') or '',
                api_key=getattr(Config, 'DOWNLOADER_API_KEY', '') or '',
                endpoints=endpoints,
            )
            # A stand-in provider in tests has no endpoints; the log line is
            # diagnostics, so it must never be the reason startup fails.
            endpoints = getattr(_provider, 'endpoints', None) or []
            names = ', '.join(getattr(e, 'name', '?') for e in endpoints[:4])
            log.info('Music downloaders ready (%s endpoints: %s%s)',
                     len(endpoints), names, '…' if len(endpoints) > 4 else '')
        except Exception as exc:  # pragma: no cover - depends on the image
            log.warning('Music downloader unavailable (%s)', type(exc).__name__)
            return None
    return _provider


def is_configured():
    client = provider()
    return bool(client and client.configured())


async def close_catalog():
    """Shut the client down. Named for compatibility with main.py."""
    if _provider is not None:
        try:
            await _provider.close()
        except Exception:
            log.debug('Closing the downloader failed', exc_info=True)


async def _quality_gate(path, track, wanted, strict):
    """Inspect a downloaded file and refuse a clear quality shortfall.

    ``strict`` (a picked /search result) explains the shortfall and points at
    /search. A direct /play keeps playing: refusing would be worse than
    playing what exists. This is what stops a 96 kbps rip being presented as a
    320 kbps request.
    """
    from pathlib import Path
    # Module-level so a caller (and the tests) can substitute the probe without
    # reaching into helpers.media.
    probe = _probe_audio or _load_probe()
    try:
        info = await probe(path, Config.MAX_TRACK_MINUTES * 60)
    except MusicError:
        Path(path).unlink(missing_ok=True)
        raise
    kbps = round(info['bitrate'] / 1000) if info['bitrate'] else 0
    if kbps and kbps < wanted * 0.85:
        log.warning('Audio quality below target · %s kbps (wanted %s) for %s',
                    kbps, wanted, track.get('title'))
        if strict:
            Path(path).unlink(missing_ok=True)
            raise MusicError(
                f'The downloader only had this at about {kbps} kbps, below the '
                f'{wanted} kbps you asked for. Open /search and pick a '
                'different result.'
            )
    else:
        log.info('Audio quality verified · %s kbps · %s Hz · %s ch · %s',
                 kbps, info['sample_rate'], info['channels'], track.get('title'))
    return info


async def _fetch(target, strict):
    """Resolve one target on the provider and return the playable file."""
    client = provider()
    if client is None:
        raise MusicError('The music downloader is not available in this deployment.')
    track = await client.resolve(target)
    limit = Config.MAX_TRACK_MINUTES * 60
    seconds = track.get('duration') or 0
    if seconds and seconds > limit:
        raise MusicError(
            f'Choose a track shorter than {Config.MAX_TRACK_MINUTES} minutes.')
    wanted = min(Config.MUSIC_QUALITY, track.get('quality') or Config.MUSIC_QUALITY)
    path = await client.download(track)
    info = await _quality_gate(path, track, wanted, strict)
    # The real length comes from the file itself, which is authoritative and
    # works even when the listing had no duration.
    real = int(info.get('duration') or 0) or seconds
    if real > limit:
        from pathlib import Path
        Path(path).unlink(missing_ok=True)
        raise MusicError(
            f'Choose a track shorter than {Config.MAX_TRACK_MINUTES} minutes.')
    duration = f'{real // 60}:{real % 60:02d}' if real else '--:--'
    return path, track['title'], duration, track['link'], track['thumbnail']


def _retry_query(chosen):
    """The search text that best describes a picked track."""
    title = (chosen.get('title') or '').strip()
    artist = (chosen.get('artist') or '').strip()
    return ' '.join(part for part in (title, artist) if part)


async def resolve_audio(query, _iv=False, chosen=None):
    """Resolve a request to a local file.

    Two shapes of request arrive here:

    * a **pick** from /search (``chosen``) — that exact recording, by id, and
      nothing else. If it cannot be downloaded the next search hit is used
      instead, and the reply names the alternative.
    * everything else — a name or a link. A link is resolved directly. A name
      is searched and the results are tried in order until one really plays,
      because a single dead video is a property of that video, not the song.
    """
    if _iv:
        raise MusicError('This bot plays audio only. Video playback is not supported.')

    client = provider()
    if client is None:
        raise MusicError(
            'The music downloader is not available in this deployment. '
            'Check the startup logs.')

    text = (query or '').strip()

    if chosen:
        target = 'track:' + str(chosen['id'])
        try:
            return await _fetch(target, strict=True)
        except MusicError as exc:
            log.info('Picked track %s failed (%s); trying the next search hit',
                     chosen.get('id'), exc)
            retry = _retry_query(chosen)
            if not retry:
                raise
            return await _first_playable(retry)

    if text.startswith('track:'):
        identifier = video_id(text[6:])
        if not identifier:
            raise MusicError('Invalid YouTube video ID.')
        return await _fetch('track:' + identifier, strict=True)

    if video_id(text) or client._looks_like_audio(text):
        return await _fetch(text, strict=False)

    if not text:
        raise MusicError('Enter a song name or a YouTube link.')

    return await _first_playable(text)


async def _first_playable(query, limit=5):
    """Search, then try results in order until one really plays.

    One video being private, region-locked or silent used to fail the whole
    request even though the next search hit was perfect. Trying a few is what
    turns "could not open that video" into a song.

    The search is bounded: a provider that never answers must not leave /play
    stuck on "searching…" with nothing to report.
    """
    client = provider()
    errors = []
    try:
        found = await asyncio.wait_for(client.search(query, limit), timeout=45)
    except asyncio.TimeoutError:
        raise MusicError(
            'Search took too long. Try again, or paste a YouTube link.')
    except MusicError:
        raise
    if not found:
        raise MusicError(
            f'No song matched “{query[:60]}”. Try “song name artist”, '
            'or paste a YouTube link.')
    for track in found:
        try:
            return await _fetch('track:' + str(track['id']), strict=True)
        except MusicError as exc:
            errors.append(exc)
            log.info('Result %s unusable (%s); trying the next one',
                     track.get('id'), exc)
    raise errors[0]


async def search_songs(query, limit=5):
    """Search and return the candidate list for the /search picker."""
    client = provider()
    if client is None:
        raise MusicError(
            'The music downloader is not available in this deployment. '
            'Check the startup logs.')
    try:
        return await asyncio.wait_for(client.search(query, limit), timeout=45)
    except asyncio.TimeoutError:
        raise MusicError('Search took too long. Try again, or paste a YouTube link.')


def looks_like_link(text):
    """True when a /play argument is a URL rather than a name."""
    return bool(re.match(r'\s*https?://', str(text or '')))
