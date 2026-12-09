"""Live music smoke check; never connects to Telegram.

Run it on the deployed host (or anywhere with network and ffmpeg):

    python scripts/check_music.py "kesariya arjit singh"

It proves the two things that break silently in production: search returns
playable ids, and one download really lands as audio that ffprobe accepts.

The downloader's base URL is deliberately never printed: it is deployment
configuration, and this output often ends up pasted into a chat.
"""
import asyncio
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Config
from helpers.errors import MusicError
from helpers.nexray import NexrayProvider


async def main():
    query = ' '.join(sys.argv[1:]).strip() or 'kesariya arjit singh'

    print(f'quality target : {Config.MUSIC_QUALITY} kbps')
    print('downloader API : ' +
          ('configured' if getattr(Config, 'DOWNLOADER_API_URL', '') else
           'NOT CONFIGURED — set DOWNLOADER_API_URL'))
    try:
        import yt_dlp
        print(f'yt-dlp fallback: {yt_dlp.version.__version__}')
    except Exception:
        print('yt-dlp fallback: missing (API search still works)')
    print('ffmpeg/ffprobe : ' +
          ('ok' if all(shutil.which(t) for t in ('ffmpeg', 'ffprobe')) else 'missing'))
    print()

    with tempfile.TemporaryDirectory(prefix='sana-music-check-') as scratch:
        provider = NexrayProvider(directory=scratch,
                                  quality=Config.MUSIC_QUALITY,
                                  base_url=getattr(Config, 'DOWNLOADER_API_URL', ''),
                                  api_key=getattr(Config, 'DOWNLOADER_API_KEY', ''))
        try:
            if not provider.configured():
                raise SystemExit('DOWNLOADER_API_URL is empty; nothing to check.')

            print(f'searching: {query}')
            tracks = await provider.search(query, 3)
            if not tracks:
                raise SystemExit('Search returned nothing.')
            for track in tracks:
                print(f'  {track["id"]}  {track["title"]}  '
                      f'({track["duration"]}s)')

            chosen = tracks[0]
            print(f'\nresolving: {chosen["id"]}')
            track = await provider.resolve('track:' + chosen['id'])
            print(f'  title   : {track["title"]}')
            print(f'  quality : {track.get("quality")} kbps claimed')

            print('\ndownloading…')
            path = await provider.download(track)
            size = Path(path).stat().st_size
            print(f'  file    : {size / 1048576:.2f} MB')

            from helpers.media import probe_audio
            info = await probe_audio(path, Config.MAX_TRACK_MINUTES * 60)
            kbps = round(info['bitrate'] / 1000) if info['bitrate'] else 0
            print(f'  audio   : {kbps} kbps · {info["sample_rate"]} Hz · '
                  f'{info["channels"]} ch · {info["duration"]:.0f}s')
            if kbps and kbps < Config.MUSIC_QUALITY * 0.85:
                print(f'\n  WARNING: below the {Config.MUSIC_QUALITY} kbps '
                      'target; a strict pick would refuse this file.')
            print('\nOK')
        except MusicError as exc:
            raise SystemExit(f'FAILED: {exc}')
        finally:
            await provider.close()


if __name__ == '__main__':
    asyncio.run(main())
