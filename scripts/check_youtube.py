"""Live YouTube source smoke check; never connects to Telegram.

Run it on the deployed host (or anywhere with network and ffmpeg):

    python scripts/check_youtube.py "kesariya arjit singh"

It proves the three things that break silently in production: yt-dlp is
installed, a search returns playable ids, and one download really lands as
audio that ffprobe accepts.
"""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers.catalog import MusicError


async def main():
    try:
        import yt_dlp
    except ImportError:
        print('FAIL: yt-dlp is not installed. Run: pip install -r requirements.txt')
        return 1
    print(f'yt-dlp: {yt_dlp.version.__version__}')

    from helpers.media import probe_audio
    from helpers.youtube import YouTubeProvider

    query = ' '.join(sys.argv[1:]) or 'kesariya arjit singh'
    with tempfile.TemporaryDirectory(prefix='sana-youtube-check-') as scratch:
        provider = YouTubeProvider(directory=scratch)
        try:
            tracks = await provider.search(query, 3)
        except MusicError as exc:
            print(f'FAIL: search failed — {exc}')
            return 1
        if not tracks:
            print('FAIL: search returned nothing')
            return 1
        print(f'Search OK: {len(tracks)} results for {query!r}')
        for track in tracks:
            print(f'  {track["title"]} | {track["artist"]} | '
                  f'{track["duration"] // 60}:{track["duration"] % 60:02d}')

        first = tracks[0]
        try:
            detailed = await provider.resolve('track:' + first['id'])
            print(f'Resolve OK: {detailed["title"]} ({detailed["id"]})')
            path = await provider.download(detailed)
        except MusicError as exc:
            print(f'FAIL: download failed — {exc}')
            return 1

        info = await probe_audio(path)
        size_mb = Path(path).stat().st_size / (1024 * 1024)
        print(f'Download OK: {size_mb:.1f} MB · '
              f'{round(info["bitrate"] / 1000)} kbps · '
              f'{info["sample_rate"]} Hz · {info["channels"]} ch · '
              f'{info["duration"]:.0f}s')
        if info['duration'] < 5:
            print('FAIL: downloaded audio is shorter than five seconds')
            return 1
    print('ALL OK')
    return 0


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
