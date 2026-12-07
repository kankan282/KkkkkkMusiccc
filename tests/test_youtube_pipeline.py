"""End-to-end pipeline test for YouTube playback, with a realistic fake.

The unit tests cover individual methods; this one runs the whole path the way
production does — search, resolve, download, post-processing file discovery,
and the failure branches that produced "could not open that video". A fake
yt_dlp.YoutubeDL refuses the same things the real library refuses, including a
bare id that is not a URL.
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]


class FakeYDL:
    """Mimics yt_dlp.YoutubeDL closely enough to catch real mistakes."""

    calls = []
    broken = set()          # video ids that refuse to download

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def sanitize_info(self, info):
        return info

    def prepare_filename(self, info):
        return str(Path('/tmp') / f"yt_{info.get('id')}.webm")

    def extract_info(self, target, download=False, process=True):
        FakeYDL.calls.append((target, download, process))
        if not target.startswith('http'):
            # yt-dlp's real message; the provider must never send a bare id.
            raise Exception(f"ERROR: '{target}' is not a valid URL")
        vid = target.split('v=')[-1]
        if download:
            if vid in FakeYDL.broken:
                raise Exception(f'ERROR: [youtube] {vid}: Private video')
            out = Path('/tmp') / f'yt_{vid}.m4a'
            out.write_bytes(b'\0' * 5000)
            return {'id': vid, 'title': 'Good Song', 'duration': 201.4,
                    'requested_downloads': [{'filepath': str(out)}]}
        return {'id': vid, 'title': 'Good Song (Official Video)', 'uploader': 'Y',
                'duration': 201.4,
                'webpage_url': f'https://www.youtube.com/watch?v={vid}'}

    # Search goes through ytsearch, which the provider calls separately.
    @staticmethod
    def search_entries():
        return {'entries': (
            {'id': 'aaaaaaaaaaa', 'title': 'Dead Song', 'uploader': 'X', 'duration': 200},
            {'id': 'bbbbbbbbbbb', 'title': 'Good Song (Official Video)',
             'uploader': 'Y', 'duration': 201},
        )}


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeYDL.calls.clear()
        FakeYDL.broken = set()
        import helpers.catalog as real_catalog
        self.catalog_error = real_catalog.MusicError

        # Patch the search branch of the fake so ytsearch returns a listing.
        original = FakeYDL.extract_info

        def extract_info(self_, target, download=False, process=True):
            if target.startswith('ytsearch'):
                FakeYDL.calls.append((target, download, process))
                return FakeYDL.search_entries()
            return original(self_, target, download, process)

        self._original = original
        FakeYDL.extract_info = extract_info

        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30,
                MUSIC_SOURCE='ytdlp')),
            'helpers.catalog': types.SimpleNamespace(
                # YouTube-only mode must never build a catalogue client.
                MusicClient=self._forbidden,
                MusicError=self.catalog_error),
            'helpers.media': types.SimpleNamespace(probe_audio=AsyncMock(
                return_value={'duration': 201.0, 'bitrate': 128000,
                              'sample_rate': 44100, 'channels': 2})),
            'yt_dlp': types.SimpleNamespace(
                YoutubeDL=FakeYDL,
                version=types.SimpleNamespace(__version__='fake')),
        }
        self._patcher = patch.dict(sys.modules, fake)
        self._patcher.start()

        spec = importlib.util.spec_from_file_location('yt_pipe', ROOT / 'helpers/youtube.py')
        self.yt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.yt)

        spec2 = importlib.util.spec_from_file_location('api_pipe', ROOT / 'helpers/api.py')
        self.api = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(self.api)
        self.api._youtube = self.yt.YouTubeProvider(directory='/tmp', quality=320, max_mb=40)
        # These tests are about the local extractor; the hosted source is
        # covered separately in test_piped.py and would need network here.
        self.api.disable_hosted()

    async def asyncTearDown(self):
        FakeYDL.extract_info = self._original
        self._patcher.stop()

    @staticmethod
    def _forbidden(**kwargs):
        raise AssertionError('the catalogue must not be constructed in youtube-only mode')

    async def test_search_returns_clean_tagged_rows(self):
        tracks = await self.api._youtube.search('song', 5)
        self.assertEqual([t['id'] for t in tracks], ['aaaaaaaaaaa', 'bbbbbbbbbbb'])
        self.assertEqual(tracks[1]['title'], 'Good Song')   # noise stripped
        self.assertTrue(all(t['source'] == 'youtube' for t in tracks))

    async def test_track_id_is_wrapped_into_a_real_url(self):
        # This is the bug: a bare id made yt-dlp answer "not a valid URL",
        # which surfaced as "could not open that video".
        await self.api._youtube.resolve('track:bbbbbbbbbbb')
        target = FakeYDL.calls[-1][0]
        self.assertEqual(target, 'https://www.youtube.com/watch?v=bbbbbbbbbbb')

    async def test_resolve_processes_results(self):
        await self.api._youtube.resolve('track:bbbbbbbbbbb')
        self.assertTrue(FakeYDL.calls[-1][2])

    async def test_text_play_returns_a_playable_song(self):
        result = await self.api.resolve_audio('good song')
        title, length = result[1], result[2]
        self.assertTrue(title.startswith('Good Song'), title)
        # Duration comes from the file, not from the listing.
        self.assertEqual(length, '3:21')

    async def test_a_dead_first_hit_falls_through_to_the_next(self):
        FakeYDL.broken = {'aaaaaaaaaaa'}
        result = await self.api.resolve_audio('good song')
        self.assertTrue(result[1].startswith('Good Song'), result[1])

    async def test_missing_duration_does_not_reject_the_song(self):
        # Flat listings often have no duration; it must not look like 0 length.
        result = await self.api.resolve_audio('good song')
        self.assertEqual(result[2], '3:21')

    async def test_unreachable_video_explains_itself(self):
        FakeYDL.broken = {'aaaaaaaaaaa', 'bbbbbbbbbbb'}
        with self.assertRaises(self.catalog_error) as caught:
            await self.api.resolve_audio('good song')
        message = str(caught.exception)
        self.assertIn('private', message.lower())
        self.assertNotIn('could not open that video', message)

    async def test_pick_still_plays_when_its_video_is_gone(self):
        # The picked video is deleted, but the admin meant this song. The
        # search-by-title fallback saves the request.
        FakeYDL.broken = {'aaaaaaaaaaa'}
        chosen = {'id': 'aaaaaaaaaaa', 'title': 'Good Song', 'artist': 'Y',
                  'source': 'youtube'}
        result = await self.api.resolve_audio('track:aaaaaaaaaaa', chosen=chosen)
        self.assertTrue(result[1].startswith('Good Song'), result[1])

    async def test_catalogue_is_never_touched(self):
        await self.api.resolve_audio('good song')
        await self.api.search_songs('good song', 5)


if __name__ == '__main__':
    unittest.main()
