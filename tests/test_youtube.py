"""The YouTube backup source, exercised with a fake yt-dlp module.

The sandbox has no network, so these tests drive the provider's own logic:
title cleanup, id validation, flat-search parsing, source tagging, and the
cross-source behaviour of helpers.api.resolve_audio.
"""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
MusicError = type('MusicError', (Exception,), {})


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeYDL:
    """Stands in for yt_dlp.YoutubeDL; returns canned search/resolve data."""

    search_payload = {}
    resolve_payload = {}
    download_payload = {}
    calls = []

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, target, download=False, process=True):
        FakeYDL.calls.append((target, download))
        if target.startswith('ytsearch'):
            return self.search_payload
        if download:
            info = dict(self.download_payload)
            path = info.get('requested_downloads', [{}])[0].get('filepath')
            if path:
                Path(path).write_bytes(b'x' * 4096)
            return info
        return self.resolve_payload

    def sanitize_info(self, info):
        return info

    def prepare_filename(self, info):
        return ''


def fake_yt_dlp():
    return types.SimpleNamespace(YoutubeDL=FakeYDL,
                                 version=types.SimpleNamespace(__version__='test'))


class TitleCleanupTests(unittest.TestCase):
    def setUp(self):
        self.yt = load('yt_clean', 'helpers/youtube.py')

    def check(self, raw, expected):
        self.assertEqual(self.yt._clean_title(raw), expected)

    def test_strips_official_video_and_audio(self):
        self.check('Kesariya (Official Video)', 'Kesariya')
        self.check('Kesariya [Official Audio]', 'Kesariya')
        self.check('Kesariya (Official Music Video)', 'Kesariya')

    def test_strips_lyrics_and_visualiser_variants(self):
        self.check('Kesariya (Lyrical)', 'Kesariya')
        self.check('Kesariya (Lyrics)', 'Kesariya')
        self.check('Kesariya | Lyrical Video', 'Kesariya')
        self.check('Kesariya (Visualizer)', 'Kesariya')

    def test_strips_trailing_channel_noise(self):
        self.check('Kesariya | T-Series', 'Kesariya')

    def test_keeps_a_real_title_intact(self):
        self.check('Tum Hi Ho Aashiqui 2', 'Tum Hi Ho Aashiqui 2')

    def test_empty_falls_back(self):
        self.check('', 'Unknown song')

    def test_video_id_validation(self):
        self.assertTrue(self.yt._safe_id('dQw4w9WgXcQ'))
        self.assertTrue(self.yt._safe_id('a_B-c12345'))
        self.assertFalse(self.yt._safe_id('../../etc'))
        self.assertFalse(self.yt._safe_id('short'))
        self.assertFalse(self.yt._safe_id(''))
        self.assertFalse(self.yt._safe_id(None))


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeYDL.search_payload = {'entries': [
            {'id': 'dQw4w9WgXcQ', 'title': 'Song A (Official Video)',
             'uploader': 'Label A', 'duration': 200, 'view_count': 1000,
             'thumbnails': [{'url': 'u1'}, {'url': 'u2'}]},
            {'id': 'aB3_-xyz12', 'title': 'Song B [Lyrics]',
             'channel': 'Label B', 'duration': 180},
            {'id': 'bad id!', 'title': 'Rejected'},      # unsafe id
            None,                                        # empty entry
        ]}
        self.yt = load('yt_search', 'helpers/youtube.py')
        self.patch = patch.dict(sys.modules, {'yt_dlp': fake_yt_dlp()})
        self.patch.start()
        self.provider = self.yt.YouTubeProvider()

    async def asyncTearDown(self):
        self.patch.stop()

    async def test_search_maps_only_safe_ids(self):
        tracks = await self.provider.search('song', limit=5)
        self.assertEqual([t['id'] for t in tracks], ['dQw4w9WgXcQ', 'aB3_-xyz12'])

    async def test_tracks_are_tagged_and_cleaned(self):
        tracks = await self.provider.search('song')
        self.assertEqual(tracks[0]['source'], 'youtube')
        self.assertEqual(tracks[0]['title'], 'Song A')
        self.assertEqual(tracks[0]['artist'], 'Label A')
        self.assertEqual(tracks[0]['duration'], 200)
        self.assertEqual(tracks[0]['thumbnail'], 'u2')
        self.assertIn('youtube.com/watch?v=dQw4w9WgXcQ', tracks[0]['link'])

    async def test_channel_is_used_when_uploader_is_missing(self):
        tracks = await self.provider.search('song')
        self.assertEqual(tracks[1]['artist'], 'Label B')

    async def test_flat_extraction_is_requested(self):
        await self.provider.search('song')
        self.assertEqual(FakeYDL.calls[-1][0][:9], 'ytsearch5')

    async def test_search_is_cached(self):
        before = len(FakeYDL.calls)
        await self.provider.search('song')
        await self.provider.search('song')
        self.assertEqual(len(FakeYDL.calls), before + 1)

    async def test_empty_query_is_refused(self):
        with self.assertRaises(self.yt.MusicError):
            await self.provider.search('   ')

    async def test_extractor_failure_becomes_a_music_error(self):
        original = FakeYDL.extract_info

        def boom(*a, **k):
            raise RuntimeError('network down')

        FakeYDL.extract_info = boom
        try:
            with self.assertRaises(self.yt.MusicError):
                await self.provider.search('song')
        finally:
            FakeYDL.extract_info = original


class ResolveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeYDL.resolve_payload = {
            'id': 'dQw4w9WgXcQ', 'title': 'Song A (Official Video)',
            'uploader': 'Label A', 'duration': 210, 'view_count': 5,
            'webpage_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
        }
        self.yt = load('yt_resolve', 'helpers/youtube.py')
        self.patch = patch.dict(sys.modules, {'yt_dlp': fake_yt_dlp()})
        self.patch.start()
        self.provider = self.yt.YouTubeProvider()

    async def asyncTearDown(self):
        self.patch.stop()

    async def test_track_id_resolves_to_a_full_track(self):
        track = await self.provider.resolve('track:dQw4w9WgXcQ')
        self.assertEqual(track['id'], 'dQw4w9WgXcQ')
        self.assertEqual(track['title'], 'Song A')
        self.assertEqual(track['source'], 'youtube')
        self.assertEqual(track['duration'], 210)

    async def test_bad_id_is_refused(self):
        with self.assertRaises(self.yt.MusicError):
            await self.provider.resolve('track:../../etc/passwd')

    async def test_non_youtube_url_is_refused(self):
        with self.assertRaises(self.yt.MusicError):
            await self.provider.resolve('https://example.com/song')


class CrossSourceTests(unittest.IsolatedAsyncioTestCase):
    """helpers.api must fall back to YouTube only when the catalogue fails."""

    async def asyncSetUp(self):
        self._patchers = []

    async def asyncTearDown(self):
        for patcher in reversed(self._patchers):
            patcher.stop()

    def build_api(self, catalogue, backup):
        """Load helpers/api.py with both sources faked for the whole test.

        api.py imports probe_audio lazily inside the quality gate, so the fake
        helpers.media must stay visible for the duration of every await, not
        just while the module is exec'd.
        """
        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30)),
            'helpers.catalog': types.SimpleNamespace(
                MusicClient=lambda **k: catalogue,
                MusicError=MusicError),
            'helpers.media': types.SimpleNamespace(
                probe_audio=AsyncMock(return_value={'duration': 100, 'bitrate': 320000,
                                                    'sample_rate': 44100, 'channels': 2})),
            'helpers.youtube': types.SimpleNamespace(
                YouTubeProvider=lambda **k: backup),
        }
        patcher = patch.dict(sys.modules, fake)
        patcher.start()
        self._patchers.append(patcher)
        spec = importlib.util.spec_from_file_location('api_multi', ROOT / 'helpers/api.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module._youtube = backup
        return module

    @staticmethod
    def track(source='jiosaavn', tid='abc12345'):
        return {'id': tid, 'title': 'Song', 'artist': 'Artist', 'duration': 100,
                'album': '', 'year': '', 'play_count': None,
                'link': 'https://example.com', 'thumbnail': '',
                'encrypted_url': None, 'quality': 320, 'source': source}

    @classmethod
    def failing_client(cls, message):
        return types.SimpleNamespace(
            resolve=AsyncMock(side_effect=MusicError(message)),
            download=AsyncMock(return_value='f.m4a'),
            close=AsyncMock())

    @classmethod
    def working_client(cls, source='youtube'):
        return types.SimpleNamespace(
            resolve=AsyncMock(return_value=cls.track(source)),
            download=AsyncMock(return_value='f.m4a'),
            close=AsyncMock())

    async def test_catalogue_failure_falls_back_to_youtube(self):
        catalogue = self.failing_client('catalogue down')
        backup = self.working_client()
        module = self.build_api(catalogue, backup)
        result = await module.resolve_audio('some song')
        self.assertEqual(result[1], 'Song')
        catalogue.resolve.assert_awaited_once()
        backup.resolve.assert_awaited_once()
        backup.download.assert_awaited_once()

    async def test_catalogue_success_never_touches_youtube(self):
        catalogue = types.SimpleNamespace(
            resolve=AsyncMock(return_value=self.track()),
            download=AsyncMock(return_value='f.m4a'), close=AsyncMock())
        backup = self.working_client()
        module = self.build_api(catalogue, backup)
        await module.resolve_audio('some song')
        backup.resolve.assert_not_awaited()

    async def test_pick_stays_on_its_own_source(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup)
        chosen = self.track('youtube', 'dQw4w9WgXcQ')
        await module.resolve_audio('track:dQw4w9WgXcQ', chosen=chosen)
        # The YouTube pick must not be re-resolved against the catalogue.
        catalogue.resolve.assert_not_awaited()
        backup.resolve.assert_awaited_once_with('track:dQw4w9WgXcQ')

    async def test_catalogue_pick_stays_on_the_catalogue(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup)
        chosen = self.track('jiosaavn', 'abc12345')
        await module.resolve_audio('track:abc12345', chosen=chosen)
        catalogue.resolve.assert_awaited_once_with('track:abc12345')
        backup.resolve.assert_not_awaited()

    async def test_both_failing_reports_the_catalogue_error(self):
        catalogue = self.failing_client('primary exploded')
        backup = self.failing_client('backup exploded')
        module = self.build_api(catalogue, backup)
        with self.assertRaises(MusicError) as caught:
            await module.resolve_audio('some song')
        self.assertIn('primary exploded', str(caught.exception))

    async def test_youtube_absent_means_catalogue_only(self):
        catalogue = types.SimpleNamespace(
            resolve=AsyncMock(return_value=self.track()),
            download=AsyncMock(return_value='f.m4a'), close=AsyncMock())
        module = self.build_api(catalogue, None)
        await module.resolve_audio('some song')
        catalogue.resolve.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
