"""Where the music comes from.

``Config.MUSIC_SOURCE`` decides the order:

* ``youtube`` (default) — YouTube. Piped, a hosted YouTube API, is tried
  first, then yt-dlp running locally. Piped needs no cookies, no JS runtime
  and no direct access to YouTube, so it survives datacenter IP blocks; the
  local extractor is the fallback when every public instance is down.
* ``piped`` — YouTube through Piped only.
* ``ytdlp`` — YouTube through the local extractor only.
* ``jiosaavn`` — the old fast catalogue only.
* ``auto`` — YouTube (Piped, then yt-dlp), then the catalogue.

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
_piped = None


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


_piped_disabled = False


def disable_piped():
    """Turn the hosted source off for this process (used by tests)."""
    global _piped_disabled
    _piped_disabled = True


def piped():
    """Build the Piped provider lazily.

    Piped is a hosted API, so it needs nothing installed and works where
    direct YouTube access is blocked. A broken import must not stop the bot;
    the local extractor still covers the request.
    """
    global _piped
    if _piped_disabled:
        return None
    if _piped is None:
        try:
            from helpers.piped import PipedProvider
            instances = getattr(Config, 'PIPED_INSTANCES', None) or None
            _piped = PipedProvider(directory='downloads',
                                   quality=Config.MUSIC_QUALITY,
                                   max_mb=Config.MAX_DOWNLOAD_MB,
                                   instances=instances)
            log.info('Piped source ready (%d instances)', len(_piped.instances))
        except Exception as exc:  # pragma: no cover
            log.warning('Piped source unavailable (%s)', type(exc).__name__)
            return None
    return _piped


def youtube_sources():
    """YouTube providers in preference order.

    Piped first: it is one HTTP call against a server that already solved the
    YouTube problem, so it needs no cookies, no JS runtime and no direct
    network path to YouTube. yt-dlp is the local fallback.
    """
    ordered = []
    if MODE in ('youtube', 'auto', 'piped'):
        hosted = piped()
        if hosted is not None:
            ordered.append(hosted)
    if MODE in ('youtube', 'auto', 'ytdlp'):
        local = youtube()
        if local is not None:
            ordered.append(local)
    return ordered


def wanted_sources():
    """The providers this deployment is configured to use, in order."""
    if MODE == 'jiosaavn':
        return [catalogue()]
    if MODE == 'piped':
        hosted = piped()
        return [hosted] if hosted else []
    if MODE == 'ytdlp':
        local = youtube()
        return [local] if local else []
    if MODE == 'auto':
        return youtube_sources() + [catalogue()]
    # Default: YouTube (Piped, then the local extractor).
    return youtube_sources()


async def close_catalog():
    for client in (_catalogue, _piped, _youtube):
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


# Flat search/expansion results often carry no duration at all. Treating a
# missing value as 0 used to reject perfectly good songs, so it is handled as
# "unknown" and checked after the download instead.
UNKNOWN_DURATION = object()


async def _fetch(client, target, strict):
    """Resolve one target on one client and return the playable file."""
    track = await client.resolve(target)
    limit = Config.MAX_TRACK_MINUTES * 60
    seconds = track.get('duration') or 0
    if seconds and seconds > limit:
        raise MusicError(f'Choose a track shorter than {Config.MAX_TRACK_MINUTES} minutes.')
    wanted = min(Config.MUSIC_QUALITY, track.get('quality') or Config.MUSIC_QUALITY)
    path = await client.download(track)
    info = await _quality_gate(path, track, wanted, strict)
    # The real length comes from the file itself, which is authoritative and
    # works even when the listing had no duration.
    real = int(info.get('duration') or 0) or seconds
    if real > limit:
        from pathlib import Path
        Path(path).unlink(missing_ok=True)
        raise MusicError(f'Choose a track shorter than {Config.MAX_TRACK_MINUTES} minutes.')
    duration = f'{real // 60}:{real % 60:02d}' if real else '--:--'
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
        # The pick came from a source this deployment no longer lists. Honour
        # the pick anyway rather than silently substituting another recording.
        # A Piped pick is still the same YouTube video id, so either YouTube
        # provider can serve it if Piped is gone.
        if origin == 'piped':
            client = piped() or youtube()
        elif origin == 'youtube':
            # A yt-dlp pick: still the same video, so Piped may serve it.
            client = youtube() or piped()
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


async def _try_search_fallbacks(query, sources, strict):
    """Search, then try results in order until one really plays.

    One video being private, region-locked or silent used to fail the whole
    request even though the next search hit was perfect. Trying a few is what
    turns "could not open that video" into a song.
    """
    errors = []
    for client in sources:
        try:
            found = await client.search(query, 5)
        except MusicError as exc:
            errors.append(exc)
            continue
        for track in found:
            try:
                return await _fetch(client, 'track:' + str(track['id']), strict)
            except MusicError as exc:
                errors.append(exc)
                log.info('YouTube result %s unusable (%s); trying the next one',
                         track.get('id'), exc)
                continue
    if errors:
        raise errors[0]
    raise MusicError(f'No song matched “{query[:60]}”. '
                     'Try “song name artist”, or use /search to pick from results.')


async def resolve_audio(query, _iv=False, chosen=None):
    """Resolve a request to a local file, trying every enabled source."""
    if _iv:
        raise MusicError('This bot plays audio only. Video playback is not supported.')

    strict = bool(chosen) or query.startswith('track:')
    sources = wanted_sources()
    if not sources:
        raise MusicError(
            'No music source is available. YouTube audio needs yt-dlp, which '
            'is missing from this deployment.'
        )

    # A plain text request benefits from retrying other search hits, because a
    # dead video is a property of that video, not of the song.
    if not chosen and not query.startswith('track:'):
        return await _try_search_fallbacks(query, sources, strict)

    errors = []
    for client, target in _plan(query, chosen):
        try:
            return await _fetch(client, target, strict)
        except MusicError as exc:
            errors.append(exc)
            log.info('%s could not serve %r (%s); trying the next source',
                     type(client).__name__, query[:60], exc)
            continue

    # The picked video itself is broken (deleted, private, region-locked). The
    # admin's intent was this song, so try a fresh search for it rather than
    # failing outright — and never silently substitute: the reply names the
    # alternative through the normal "now playing" card.
    if chosen:
        title = (chosen.get('title') or '').strip()
        artist = (chosen.get('artist') or '').strip()
        retry = ' '.join(part for part in (title, artist) if part)
        if retry:
            log.info('Picked track %s failed; searching again for %r',
                     chosen.get('id'), retry)
            try:
                return await _try_search_fallbacks(retry, sources, strict=False)
            except MusicError:
                pass
    raise errors[0]
