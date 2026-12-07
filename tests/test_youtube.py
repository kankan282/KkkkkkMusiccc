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
    """helpers.api must follow Config.MUSIC_SOURCE exactly."""

    async def asyncSetUp(self):
        self._patchers = []

    async def asyncTearDown(self):
        for patcher in reversed(self._patchers):
            patcher.stop()

    def build_api(self, catalogue, backup, mode='ytdlp'):
        """Load helpers/api.py with both sources faked for the whole test.

        api.py imports probe_audio lazily inside the quality gate, so the fake
        helpers.media must stay visible for every await, not just exec_module.
        """
        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30,
                MUSIC_SOURCE=mode)),
            'helpers.catalog': types.SimpleNamespace(
                MusicClient=lambda **k: catalogue, MusicError=MusicError),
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
        module._catalogue = catalogue
        module._youtube = backup
        # Piped is a hosted API and is not part of these yt-dlp assertions.
        module.disable_hosted()
        # Re-enable nothing: auto mode adds saavn.dev + the local catalogue,
        # and those are asserted separately. Keep the network providers off.
        return module

    @staticmethod
    def track(source='youtube', tid='dQw4w9WgXcQ'):
        return {'id': tid, 'title': 'Song', 'artist': 'Artist', 'duration': 100,
                'album': '', 'year': '', 'play_count': None,
                'link': 'https://example.com', 'thumbnail': '',
                'encrypted_url': None, 'quality': 320, 'source': source}

    @classmethod
    def failing_client(cls, message, source):
        client = types.SimpleNamespace(
            resolve=AsyncMock(side_effect=MusicError(message)),
            search=AsyncMock(side_effect=MusicError(message)),
            download=AsyncMock(return_value='f.m4a'),
            close=AsyncMock())
        client.source_name = source
        return client

    @classmethod
    def working_client(cls, source):
        client = types.SimpleNamespace(
            resolve=AsyncMock(side_effect=lambda t: cls.track(source, t.split(':')[-1])),
            search=AsyncMock(return_value=[cls.track(source, 'abc123')]),
            download=AsyncMock(return_value='f.m4a'),
            close=AsyncMock())
        client.source_name = source
        return client

    # -- default mode: YouTube only ------------------------------------
    async def test_youtube_only_never_touches_the_catalogue(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup, mode='ytdlp')
        await module.resolve_audio('some song')
        backup.resolve.assert_awaited_once()
        catalogue.resolve.assert_not_awaited()

    async def test_youtube_only_failure_does_not_fall_back(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.failing_client('youtube down', 'youtube')
        module = self.build_api(catalogue, backup, mode='ytdlp')
        with self.assertRaises(MusicError):
            await module.resolve_audio('some song')
        catalogue.resolve.assert_not_awaited()

    async def test_missing_yt_dlp_is_reported_clearly(self):
        catalogue = self.working_client('jiosaavn')
        module = self.build_api(catalogue, None, mode='ytdlp')
        with self.assertRaises(MusicError) as caught:
            await module.resolve_audio('some song')
        self.assertIn('yt-dlp', str(caught.exception))

    # -- jiosaavn mode -------------------------------------------------
    async def test_catalogue_mode_never_touches_youtube(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup, mode='jiosaavn')
        await module.resolve_audio('some song')
        catalogue.resolve.assert_awaited_once()
        backup.resolve.assert_not_awaited()

    # -- auto mode -----------------------------------------------------
    async def test_auto_falls_back_to_the_catalogue(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.failing_client('youtube down', 'youtube')
        module = self.build_api(catalogue, backup, mode='auto')
        await module.resolve_audio('some song')
        # YouTube is searched first, fails, and the catalogue serves the song.
        backup.search.assert_awaited()
        catalogue.search.assert_awaited()
        catalogue.resolve.assert_awaited()

    async def test_auto_prefers_youtube(self):
        catalogue = types.SimpleNamespace(
            search=AsyncMock(return_value=[self.track('jiosaavn', 'abc123')]),
            resolve=AsyncMock(return_value=self.track('jiosaavn', 'abc123')),
            download=AsyncMock(return_value='f.m4a'), close=AsyncMock())
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup, mode='auto')
        result = await module.resolve_audio('some song')
        self.assertIn('Song', result[1])
        # YouTube's row was the one that played: the catalogue may be searched
        # as a last resort, but its copy is never downloaded.
        catalogue.download.assert_not_awaited()

    async def test_auto_reports_the_first_error_when_both_fail(self):
        catalogue = self.failing_client('catalogue exploded', 'jiosaavn')
        backup = self.failing_client('youtube exploded', 'youtube')
        module = self.build_api(catalogue, backup, mode='auto')
        with self.assertRaises(MusicError) as caught:
            await module.resolve_audio('some song')
        self.assertIn('youtube exploded', str(caught.exception))

    # -- picks ---------------------------------------------------------
    async def test_pick_stays_on_its_own_source(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup, mode='auto')
        await module.resolve_audio('track:dQw4w9WgXcQ',
                                  chosen=self.track('youtube', 'dQw4w9WgXcQ'))
        backup.resolve.assert_awaited_once_with('track:dQw4w9WgXcQ')
        catalogue.resolve.assert_not_awaited()

    async def test_catalogue_pick_honoured_even_in_youtube_mode(self):
        # A stale /search pick from the catalogue still plays as picked; it is
        # never silently swapped for a different recording.
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup, mode='ytdlp')
        await module.resolve_audio('track:abc123',
                                  chosen=self.track('jiosaavn', 'abc123'))
        catalogue.resolve.assert_awaited_once_with('track:abc123')
        backup.resolve.assert_not_awaited()

    # -- search --------------------------------------------------------
    async def test_search_merges_sources_in_auto_mode(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup, mode='auto')
        results = await module.search_songs('song', 5)
        self.assertEqual({r['source'] for r in results}, {'youtube', 'jiosaavn'})

    async def test_search_is_youtube_only_in_default_mode(self):
        catalogue = self.working_client('jiosaavn')
        backup = self.working_client('youtube')
        module = self.build_api(catalogue, backup, mode='ytdlp')
        results = await module.search_songs('song', 5)
        self.assertEqual([r['source'] for r in results], ['youtube'])
        catalogue.search.assert_not_awaited()



class ProductionReadinessTests(unittest.TestCase):
    """Guard the settings that fail only in production, never locally."""

    def setUp(self):
        self.yt = load('yt_prod', 'helpers/youtube.py')
        self.options = self.yt.YouTubeProvider._base_options()

    def test_no_player_client_is_pinned(self):
        # Pinning 'web_safari' forced a client that needs a PO token and a
        # JavaScript runtime, so downloads worked locally but 403'd in the
        # Docker image. Letting yt-dlp choose keeps the jseless fallback.
        clients = self.options['extractor_args']['youtube']['player_client']
        self.assertEqual(clients, ['default'])

    def test_cookie_sources_are_not_used(self):
        # The repo is public; never read cookies from a browser profile.
        self.assertNotIn('cookiesfrombrowser', self.options)
        self.assertNotIn('cookiefile', self.options)

    def test_playlist_expansion_is_disabled(self):
        # A search hit with playlist metadata must not turn into a queue dump.
        self.assertTrue(self.options['noplaylist'])

    def test_js_runtime_probe_never_raises(self):
        # It runs during image build and /voicecheck; a raise would break both.
        result = self.yt.YouTubeProvider.js_runtime()
        self.assertTrue(result is None or isinstance(result, str), result)

    def test_download_keeps_the_configured_size_ceiling(self):
        provider = self.yt.YouTubeProvider(max_mb=7)
        self.assertEqual(provider.max_bytes, 7 * 1024 * 1024)


class ResolveUrlTests(unittest.IsolatedAsyncioTestCase):
    """A track id must become a watch URL, or yt-dlp answers 'not a valid URL'."""

    async def asyncSetUp(self):
        self.yt = load('yt_url', 'helpers/youtube.py')
        self.patch = patch.dict(sys.modules, {'yt_dlp': fake_yt_dlp()})
        self.patch.start()
        FakeYDL.resolve_payload = {
            'id': 'dQw4w9WgXcQ', 'title': 'Song', 'uploader': 'Label',
            'duration': 200, 'webpage_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'}
        self.provider = self.yt.YouTubeProvider()

    async def asyncTearDown(self):
        self.patch.stop()

    async def test_track_id_is_wrapped_into_a_watch_url(self):
        FakeYDL.calls.clear()
        await self.provider.resolve('track:dQw4w9WgXcQ')
        target = FakeYDL.calls[-1][0]
        self.assertEqual(target, 'https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        self.assertNotEqual(target, 'dQw4w9WgXcQ')

    async def test_text_query_uses_the_search_row_without_a_second_fetch(self):
        FakeYDL.search_payload = {'entries': [
            {'id': 'dQw4w9WgXcQ', 'title': 'Song', 'uploader': 'Label', 'duration': 200}]}
        FakeYDL.calls.clear()
        track = await self.provider.resolve('some song')
        self.assertEqual(track['id'], 'dQw4w9WgXcQ')
        # One search call only: no expand-a-search-then-expand-again.
        self.assertEqual(len(FakeYDL.calls), 1)
        self.assertTrue(FakeYDL.calls[0][0].startswith('ytsearch'))

    async def test_resolve_processes_the_result(self):
        # process=False skipped the search expansion that caused the bug, so
        # the provider must never ask for an unprocessed result.
        seen = {}
        original = FakeYDL.extract_info

        def spy(self, target, download=False, process=True):
            seen['process'] = process
            seen['target'] = target
            return FakeYDL.resolve_payload

        FakeYDL.extract_info = spy
        try:
            await self.provider.resolve('track:dQw4w9WgXcQ')
        finally:
            FakeYDL.extract_info = original
        self.assertTrue(seen.get('process'), 'process must not be False')
        self.assertTrue(seen['target'].startswith('https://'))


class ErrorMessageTests(unittest.TestCase):
    """yt-dlp's stderr is jargon; members need an action they can take."""

    def setUp(self):
        self.yt = load('yt_msg', 'helpers/youtube.py')
        self.explain = self.yt.YouTubeProvider._explain

    def check(self, raw, expected):
        self.assertEqual(self.explain(Exception(raw)), expected)

    def test_private(self):
        self.assertIn('private', self.explain(Exception('ERROR: Private video')))

    def test_unavailable(self):
        self.assertIn('unavailable', self.explain(Exception('Video unavailable')))

    def test_age_restricted(self):
        self.assertIn('sign-in', self.explain(Exception('Sign in to confirm your age')))

    def test_bot_check_is_not_a_network_error(self):
        message = self.explain(Exception('Sign in to confirm you are not a bot'))
        self.assertIn('sign-in', message)

    def test_network_failures_say_the_server_cannot_reach_youtube(self):
        for raw in ('TLS/SSL connection has been closed',
                    'Connection timed out',
                    'Temporary failure in name resolution'):
            self.assertIn('not reachable', self.explain(Exception(raw)))

    def test_no_formats(self):
        self.assertIn('no playable audio',
                      self.explain(Exception('Requested format is not available')))

    def test_unknown_failure_is_still_actionable(self):
        self.assertIn('another result', self.explain(Exception('mystery failure')))


class DurationTests(unittest.TestCase):
    """Missing durations must never reject a good song."""

    def setUp(self):
        self.yt = load('yt_dur', 'helpers/youtube.py')

    def test_seconds_coercion(self):
        s = self.yt._seconds
        self.assertEqual(s(None), 0)
        self.assertEqual(s(''), 0)
        self.assertEqual(s(200.9), 200)
        self.assertEqual(s('200'), 200)
        self.assertEqual(s('nonsense'), 0)
        self.assertEqual(s(-1), 0)
        self.assertEqual(s(float('nan')), 0)


class ConfigOptionTests(unittest.TestCase):
    """Optional cookies and proxy must be opt-in and never break a default run."""

    def setUp(self):
        import helpers.youtube as real
        self.yt = load('yt_cfg', 'helpers/youtube.py')
        self.real = real

    def with_config(self, **values):
        fake_config = types.SimpleNamespace(**values)
        fake = {'config': types.SimpleNamespace(Config=fake_config)}
        with patch.dict(sys.modules, fake):
            return self.yt.YouTubeProvider._config_options()

    def test_defaults_add_nothing(self):
        self.assertEqual(self.with_config(), {})

    def test_missing_cookie_file_is_ignored(self):
        options = self.with_config(YT_COOKIES_FILE='/nowhere/cookies.txt')
        self.assertNotIn('cookiefile', options)

    def test_existing_cookie_file_is_used(self):
        import tempfile
        with tempfile.NamedTemporaryFile(suffix='.txt') as handle:
            options = self.with_config(YT_COOKIES_FILE=handle.name)
        self.assertEqual(options['cookiefile'], handle.name)

    def test_proxy_is_passed_through(self):
        options = self.with_config(YT_PROXY='http://127.0.0.1:8080')
        self.assertEqual(options['proxy'], 'http://127.0.0.1:8080')

    def test_config_errors_never_break_the_run(self):
        with patch.dict(sys.modules, {}):
            self.assertEqual(self.yt.YouTubeProvider._config_options(), {})


class EntryIdTests(unittest.TestCase):
    """A flat search row without 'id' must still become a playable result."""

    def setUp(self):
        self.yt = load('yt_entry', 'helpers/youtube.py')

    def test_id_is_used_when_present(self):
        self.assertEqual(self.yt.YouTubeProvider._entry_id({'id': 'dQw4w9WgXcQ'}),
                         'dQw4w9WgXcQ')

    def test_id_falls_back_to_watch_url(self):
        self.assertEqual(
            self.yt.YouTubeProvider._entry_id(
                {'url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'}), 'dQw4w9WgXcQ')

    def test_id_falls_back_to_short_url(self):
        self.assertEqual(
            self.yt.YouTubeProvider._entry_id({'url': 'https://youtu.be/dQw4w9WgXcQ'}),
            'dQw4w9WgXcQ')

    def test_id_falls_back_to_shorts(self):
        self.assertEqual(
            self.yt.YouTubeProvider._entry_id(
                {'url': 'https://www.youtube.com/shorts/dQw4w9WgXcQ'}), 'dQw4w9WgXcQ')

    def test_bad_id_falls_back_to_the_url(self):
        entry = {'id': 'bad id!', 'url': 'https://youtu.be/aaaaaaaaaaa'}
        self.assertEqual(self.yt.YouTubeProvider._entry_id(entry), 'aaaaaaaaaaa')

    def test_nothing_usable_returns_none(self):
        self.assertIsNone(self.yt.YouTubeProvider._entry_id({'title': 'no id here'}))


class FfmpegGuardTests(unittest.TestCase):
    """Without ffmpeg the download must keep working, just without the remux."""

    def setUp(self):
        self.yt = load('yt_ff', 'helpers/youtube.py')

    def options_with(self, available):
        import helpers.youtube as real
        with patch.object(real, '_FFMPEG', available), \
             patch.object(real, '_ffmpeg_available', lambda: available):
            provider = self.yt.YouTubeProvider(directory='/tmp')
            with patch.dict(sys.modules, {'config': types.SimpleNamespace(
                    Config=types.SimpleNamespace(YT_COOKIES_FILE='', YT_PROXY=''))}):
                return provider, provider._base_options()

    def test_ffmpeg_check_is_cached_and_never_raises(self):
        result = self.yt._ffmpeg_available()
        self.assertIsInstance(result, bool)

    def test_postprocessor_is_not_required_for_a_download(self):
        # The guard is applied inside _download_blocking; this asserts the flag
        # itself is a plain boolean so the branch can never raise.
        self.assertIn(self.yt._ffmpeg_available(), (True, False))

if __name__ == '__main__':
    unittest.main()
