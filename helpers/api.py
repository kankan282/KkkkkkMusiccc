"""Compatibility bridge for the built-in music provider."""
import logging
from config import Config
from helpers.catalog import MusicClient, MusicError

log = logging.getLogger(__name__)

provider = MusicClient(quality=Config.MUSIC_QUALITY, max_mb=Config.MAX_DOWNLOAD_MB)


async def close_catalog():
    await provider.close()


async def resolve_audio(query, _iv=False, chosen=None):
    """Resolve a request to a local file.

    ``chosen`` is a track dict picked from /search. It is authoritative: the
    exact recording the admin tapped is downloaded by its own song id, so a
    later text search can never swap in a different version.
    """
    if _iv:
        raise MusicError("music library provides audio. Video playback is not supported.")
    if chosen:
        # Re-fetch by id (fresh metadata and stream URLs), never by title.
        track = await provider.resolve("track:" + str(chosen["id"]))
    else:
        track = await provider.resolve(query)
    if track["duration"] > Config.MAX_TRACK_MINUTES * 60:
        raise MusicError(f"Choose a track shorter than {Config.MAX_TRACK_MINUTES} minutes.")
    path = await provider.download(track)
    from helpers.media import probe_audio
    from helpers.catalog import MusicError as _MusicError
    try:
        info = await probe_audio(path, Config.MAX_TRACK_MINUTES * 60)
        # Provider metadata claims 320 but the CDN may only hold 96. When that
        # happens for a /search pick, tell the truth instead of calling 96 kbps
        # "high quality". Direct /play keeps playing — refusing would be worse.
        wanted = min(Config.MUSIC_QUALITY, track.get("quality") or Config.MUSIC_QUALITY)
        kbps = round(info["bitrate"] / 1000) if info["bitrate"] else 0
        if kbps and kbps < wanted * 0.85:
            log.warning("Audio quality below target · %s kbps (wanted %s) for %s",
                        kbps, wanted, track.get("title"))
            if query.startswith("track:"):
                raise MusicError(
                    f"This recording is only available at about {kbps} kbps. "
                    "Open /search and pick a different result (often a newer album) "
                    "for the full-quality version."
                )
        else:
            log.info("Audio quality verified · %s kbps · %s Hz · %s ch · %s",
                     kbps, info["sample_rate"], info["channels"], track.get("title"))
    except _MusicError:
        from pathlib import Path
        Path(path).unlink(missing_ok=True)
        raise
    duration = f"{track['duration'] // 60}:{track['duration'] % 60:02d}"
    return path, track['title'], duration, track['link'], track['thumbnail']
