"""Music resolution across more than one source.

JioSaavn is the primary catalogue: fast, keyless, and it serves the 320 kbps
AAC the quality gate expects. YouTube (through yt-dlp) is the backup: it
covers the indie, live and regional material the primary catalogue misses. A
request only fails after both have had a turn.
"""
import logging
from config import Config
from helpers.catalog import MusicClient, MusicError

log = logging.getLogger(__name__)

provider = MusicClient(quality=Config.MUSIC_QUALITY, max_mb=Config.MAX_DOWNLOAD_MB)
_youtube = None


def youtube():
    """Build the backup provider lazily.

    yt-dlp is imported only when the backup is actually needed, so a missing
    yt-dlp install degrades to "primary only" instead of stopping the bot from
    starting.
    """
    global _youtube
    if _youtube is None:
        try:
            import yt_dlp  # noqa: F401  (proves the dependency is present)
            from helpers.youtube import YouTubeProvider
            _youtube = YouTubeProvider(directory='downloads',
                                       quality=Config.MUSIC_QUALITY,
                                       max_mb=Config.MAX_DOWNLOAD_MB)
            log.info('YouTube backup source ready (yt-dlp %s)', yt_dlp.version.__version__)
        except Exception as exc:  # pragma: no cover - depends on the image
            log.warning('YouTube backup source unavailable (%s)', type(exc).__name__)
            return None
    return _youtube


async def close_catalog():
    for client in (provider, _youtube):
        close = getattr(client, 'close', None)
        if close:
            try:
                await close()
            except Exception:
                log.debug('Closing %s failed', type(client).__name__, exc_info=True)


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
                'Open /search and pick a different result '
                '(often a newer album) for the full-quality version.'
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

    A pick from /search carries its source, so it is downloaded exactly where
    it was found. Anything else walks the primary catalogue first and only
    then the backup.
    """
    primary, backup = provider, youtube()
    if chosen:
        # Authoritative: download the exact recording that was tapped, by id.
        target = 'track:' + str(chosen['id'])
        if chosen.get('source') == 'youtube':
            if backup is None:
                raise MusicError('The YouTube source is not available in this deployment.')
            return [(backup, target)]
        return [(primary, target)]
    if query.startswith('track:'):
        # A bare id: the catalogue owns its own ids, the backup the rest.
        attempts = [(primary, query)]
        if backup is not None:
            attempts.append((backup, query))
        return attempts
    attempts = [(primary, query)]
    if backup is not None:
        attempts.append((backup, query))
    return attempts


async def resolve_audio(query, _iv=False, chosen=None):
    """Resolve a request to a local file, trying every source in turn."""
    if _iv:
        raise MusicError('music library provides audio. Video playback is not supported.')

    strict = bool(chosen) or query.startswith('track:')
    attempts = _plan(query, chosen)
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
    # The first failure is the most relevant message for the user: it comes
    # from the catalogue they meant.
    raise errors[0]
