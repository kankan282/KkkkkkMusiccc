"""Where the music comes from.

``Config.MUSIC_SOURCE`` decides the order:

* ``youtube`` (default) — YouTube only, through yt-dlp. It carries the widest
  catalogue, so the song a member asks for is almost always there.
* ``jiosaavn`` — the old fast catalogue only, and the bot works without yt-dlp.
* ``auto`` — YouTube first, the catalogue when YouTube cannot serve.

A request only fails after every enabled source has had a turn, and the first
error is the one reported because it comes from the source the admin meant.
"""
import logging
from config import Config
from helpers.catalog import MusicClient, MusicError

log = logging.getLogger(__name__)

MODE = getattr(Config, 'MUSIC_SOURCE', 'youtube')

# The catalogue is built lazily: in the default (YouTube-only) mode it is never
# touched at all, so a catalogue outage can never affect playback.
_catalogue = None
_youtube = None


def catalogue():
    global _catalogue
    if _catalogue is None:
        _catalogue = MusicClient(quality=Config.MUSIC_QUALITY,
                                 max_mb=Config.MAX_DOWNLOAD_MB)
    return _catalogue


def youtube():
    """Build the YouTube provider lazily.

    A missing or broken yt-dlp must not stop the bot from starting: the error
    is logged, ``None`` is returned, and callers report a clear message.
    """
    global _youtube
    if _youtube is None:
        try:
            import yt_dlp
            from helpers.youtube import YouTubeProvider
            _youtube = YouTubeProvider(directory='downloads',
                                       quality=Config.MUSIC_QUALITY,
                                       max_mb=Config.MAX_DOWNLOAD_MB)
            log.info('YouTube source ready (yt-dlp %s)', yt_dlp.version.__version__)
        except Exception as exc:  # pragma: no cover - depends on the image
            log.warning('YouTube source unavailable (%s)', type(exc).__name__)
            return None
    return _youtube


def wanted_sources():
    """The providers this deployment is configured to use, in order."""
    if MODE == 'jiosaavn':
        return [catalogue()]
    backup = youtube()
    if MODE == 'auto':
        return ([backup] if backup else []) + [catalogue()]
    # Default: YouTube only.
    return [backup] if backup else []


async def close_catalog():
    for client in (_catalogue, _youtube):
        close = getattr(client, 'close', None)
        if close:
            try:
                await close()
            except Exception:
                log.debug('Closing %s failed', type(client).__name__, exc_info=True)


async def search_songs(query, limit=5):
    """Search the configured sources and merge the results.

    In YouTube-only mode this is one request. In ``auto`` mode the catalogue
    tops up only when YouTube comes up short, so the common path stays fast.
    Picks remember where they came from and are downloaded from exactly there.
    """
    results = []
    errors = []
    for client in wanted_sources():
        if len(results) >= limit:
            break
        try:
            found = await client.search(query, limit - len(results))
        except MusicError as exc:
            errors.append(exc)
            continue
        except Exception as exc:  # a provider bug must not kill /search
            log.warning('%s search failed (%s)', type(client).__name__, exc)
            errors.append(MusicError('A music source failed. Try again shortly.'))
            continue
        for track in found:
            if all(t['id'] != track['id'] or t.get('source') != track.get('source')
                   for t in results):
                results.append(track)
    if not results and errors:
        raise errors[0]
    return results[:limit]


async def _quality_gate(path, track, wanted, strict):
    """Inspect a downloaded file and refuse a clear quality shortfall.

    ``strict`` (a picked /search result) explains the shortfall and points at
    /search. A direct /play keeps playing: refusing would be worse than
    playing what exists.
    """
    from pathlib import Path
    from helpers.media import probe_audio
    try:
        info = await probe_audio(path, Config.MAX_TRACK_MINUTES * 60)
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
                f'This recording is only available at about {kbps} kbps. '
                'Open /search and pick a different result for a better copy.'
            )
    else:
        log.info('Audio quality verified · %s kbps · %s Hz · %s ch · %s',
                 kbps, info['sample_rate'], info['channels'], track.get('title'))
    return info


async def _fetch(client, target, strict):
    """Resolve one target on one client and return the playable file."""
    track = await client.resolve(target)
    if track['duration'] > Config.MAX_TRACK_MINUTES * 60:
        raise MusicError(f'Choose a track shorter than {Config.MAX_TRACK_MINUTES} minutes.')
    wanted = min(Config.MUSIC_QUALITY, track.get('quality') or Config.MUSIC_QUALITY)
    path = await client.download(track)
    await _quality_gate(path, track, wanted, strict)
    duration = f"{track['duration'] // 60}:{track['duration'] % 60:02d}"
    return path, track['title'], duration, track['link'], track['thumbnail']


def _plan(query, chosen):
    """Order the (client, target) attempts for this request.

    A pick from /search carries its source and is downloaded from exactly
    there. Everything else follows the configured order.
    """
    sources = wanted_sources()
    if chosen:
        # Authoritative: the exact recording that was tapped, by id.
        target = 'track:' + str(chosen['id'])
        origin = chosen.get('source')
        match = [client for client in sources
                 if getattr(client, 'source_name', None) == origin]
        if match:
            return [(match[0], target)]
        # The pick came from a source this deployment no longer uses. Honour
        # the pick anyway rather than silently substituting another recording.
        if origin == 'youtube':
            client = youtube()
        elif origin == 'jiosaavn':
            client = catalogue()
        else:
            client = sources[0] if sources else None
        if client is None:
            raise MusicError('The YouTube source is not available in this deployment.')
        return [(client, target)]
    if query.startswith('track:'):
        # A bare id belongs to whichever source recognises it.
        return [(client, query) for client in sources]
    return [(client, query) for client in sources]


async def resolve_audio(query, _iv=False, chosen=None):
    """Resolve a request to a local file, trying every enabled source."""
    if _iv:
        raise MusicError('This bot plays audio only. Video playback is not supported.')

    strict = bool(chosen) or query.startswith('track:')
    attempts = _plan(query, chosen)
    if not attempts:
        raise MusicError(
            'No music source is available. YouTube audio needs yt-dlp, which '
            'is missing from this deployment.'
        )
    errors = []
    for client, target in attempts:
        try:
            return await _fetch(client, target, strict)
        except MusicError as exc:
            errors.append(exc)
            if len(attempts) > 1:
                log.info('%s could not serve %r (%s); trying the next source',
                         type(client).__name__, query[:60], exc)
            continue
    raise errors[0]
