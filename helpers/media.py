"""Bounded local audio inspection before handing a file to the voice engine."""
import asyncio
import json
import logging
import math
from helpers.catalog import MusicError

log = logging.getLogger(__name__)


async def probe_audio(path, max_duration=3600):
    """Return ``{'duration', 'bitrate', 'sample_rate', 'channels'}`` for the first audio stream."""
    process = await asyncio.create_subprocess_exec(
        'ffprobe', '-v', 'error', '-select_streams', 'a:0',
        '-show_entries',
        'stream=codec_type,sample_rate,channels,bit_rate:format=duration,bit_rate',
        '-of', 'json', str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
        data = json.loads(output)
        streams = data.get('streams') or []
        duration = float(data.get('format', {}).get('duration', 0) or 0)
        if process.returncode or not streams or not math.isfinite(duration) or duration <= 0:
            raise ValueError('Invalid audio')
        if duration > max_duration:
            raise MusicError('Choose a shorter audio file for this listening room.')
        stream = streams[0]
        bitrate = stream.get('bit_rate') or data.get('format', {}).get('bit_rate')
        return {
            'duration': duration,
            'bitrate': int(bitrate or 0),
            'sample_rate': int(stream.get('sample_rate') or 0),
            'channels': int(stream.get('channels') or 0),
        }
    except (ValueError, asyncio.TimeoutError) as exc:
        raise MusicError('This audio is incomplete or cannot be played. Try another result.') from exc
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def validate_audio(path, max_duration=3600):
    """Compatibility wrapper: validate only, return nothing."""
    await probe_audio(path, max_duration)


async def assert_good_quality(path, wanted_kbps=320):
    """Raise when the downloaded file is clearly below the requested bitrate.

    JioSaavn serves 96 kbps AAC for plenty of catalogue entries even when the
    metadata claims 320. Silently playing that is what "quality is bad" feels
    like, so surface it instead of pretending the request was honoured.
    """
    from helpers.catalog import MusicError as _MusicError

    try:
        info = await probe_audio(path)
    except _MusicError:
        raise
    kbps = round(info['bitrate'] / 1000) if info['bitrate'] else 0
    if not kbps:
        return  # ffprobe gave no bitrate: cannot judge, do not block playback.
    # Allow ~15% slack: AAC VBR reports a little under the nominal target.
    if kbps < wanted_kbps * 0.85:
        raise MusicError(
            f'The provider only has this track at about {kbps} kbps. '
            f'Pick another result with /search, or try the same song from a different album.'
        )
    log.info('Audio quality verified · %s kbps %s Hz %s ch',
             kbps, info['sample_rate'], info['channels'])
