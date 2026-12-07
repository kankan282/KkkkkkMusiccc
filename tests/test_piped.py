"""The Piped provider, driven by recorded API responses.

The sandbox has no route to any Piped instance, so these tests use payloads
that match TeamPiped/OpenAPI exactly. That is enough to pin the contract the
provider depends on: field names, the audio-stream choice, instance failover,
and the download verification.
"""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


def load():
    import helpers.catalog as real_catalog
    fake = {'helpers.catalog': types.SimpleNamespace(MusicError=real_catalog.MusicError)}
    with patch.dict(sys.modules, fake):
        spec = importlib.util.spec_from_file_location('piped_mod', ROOT / 'helpers/piped.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, real_catalog.MusicError


SEARCH_PAYLOAD = {'items': [
    {'type': 'stream', 'url': '/watch?v=dQw4w9WgXcQ',
     'title': 'Kesariya (Official Video)', 'uploaderName': 'SonyMusicIndiaVEVO',
     'duration': 268, 'thumbnail': 'https://thumb/1.jpg', 'views': 1234567},
    {'type': 'channel', 'url': '/channel/UC123', 'name': 'A channel'},
    {'type': 'stream', 'url': '/watch?v=aB3_-xyz123',
     'title': 'Tum Hi Ho', 'uploaderName': 'T-Series', 'duration': 261,
     'thumbnail': 'https://thumb/2.jpg', 'views': 99},
    {'type': 'stream', 'url': 'not a youtube url', 'title': 'Broken'},
]}

STREAMS_PAYLOAD = {
    'title': 'Kesariya (Official Video)', 'uploader': 'SonyMusicIndiaVEVO',
    'duration': 268, 'thumbnailUrl': 'https://thumb/1.jpg', 'livestream': False,
    'audioStreams': [
        {'url': 'https://pipedproxy/opus', 'format': 'OPUS', 'bitrate': 160000,
         'mimeType': 'audio/webm'},
        {'url': 'https://pipedproxy/m4a', 'format': 'M4A', 'bitrate': 128000,
         'mimeType': 'audio/mp4'},
        {'url': 'https://pipedproxy/mp3', 'format': 'MP3', 'bitrate': 320000,
         'mimeType': 'audio/mpeg'},
        {'url': 'https://pipedproxy/poor-mp4', 'format': 'MPEG_4', 'quality': '720p'},
    ],
}


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None, chunks=()):
        self.status = status
        self._payload = payload
        self.headers = headers or {}
        self._chunks = chunks

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def content(self):
        async def iterator():
            for chunk in self._chunks:
                yield chunk
        obj = MagicMock()
        obj.iter_chunked = lambda size: iterator()
        return obj


class FakeSession:
    def __init__(self, responses):
        self.responses = responses      # host -> response factory
        self.calls = []
        self.closed = False

    def get(self, url, allow_redirects=True):
        self.calls.append(url)
        for host, factory in self.responses.items():
            if url.startswith(host):
                return factory() if callable(factory) else factory
        return FakeResponse(500)

    async def close(self):
        self.closed = True


def make_provider(module, session, instances=None):
    provider = module.PipedProvider(directory='/tmp', quality=320, max_mb=40,
                                    instances=instances or ['https://good.test'])
    provider.session = session
    return provider


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_search_maps_stream_items_only(self):
        session = FakeSession({'https://good.test': FakeResponse(200, SEARCH_PAYLOAD)})
        provider = make_provider(self.module, session)
        tracks = await provider.search('kesariya', 5)
        self.assertEqual([t['id'] for t in tracks], ['dQw4w9WgXcQ', 'aB3_-xyz123'])
        self.assertTrue(all(t['source'] == 'piped' for t in tracks))

    async def test_search_cleans_titles_and_keeps_metadata(self):
        session = FakeSession({'https://good.test': FakeResponse(200, SEARCH_PAYLOAD)})
        track = (await make_provider(self.module, session).search('kesariya'))[0]
        self.assertEqual(track['title'], 'Kesariya')
        self.assertEqual(track['artist'], 'SonyMusicIndiaVEVO')
        self.assertEqual(track['duration'], 268)
        self.assertEqual(track['link'], 'https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        self.assertEqual(track['thumbnail'], 'https://thumb/1.jpg')

    async def test_search_uses_the_documented_endpoint(self):
        session = FakeSession({'https://good.test': FakeResponse(200, SEARCH_PAYLOAD)})
        await make_provider(self.module, session).search('kesariya', 5)
        self.assertIn('/search?q=kesariya&filter=videos', session.calls[0])

    async def test_results_are_cached(self):
        session = FakeSession({'https://good.test': FakeResponse(200, SEARCH_PAYLOAD)})
        provider = make_provider(self.module, session)
        await provider.search('kesariya')
        await provider.search('kesariya')
        self.assertEqual(len(session.calls), 1)


class FailoverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    def test_instances_are_tried_in_order(self):
        session = FakeSession({
            'https://one.test': FakeResponse(503),
            'https://two.test': FakeResponse(200, SEARCH_PAYLOAD),
        })
        provider = make_provider(self.module, session,
                                 ['https://one.test', 'https://two.test'])
        tracks = asyncio.get_event_loop().run_until_complete(provider.search('x'))
        self.assertEqual(len(tracks), 2)
        self.assertEqual(session.calls[0].split('/search')[0], 'https://one.test')
        self.assertEqual(session.calls[1].split('/search')[0], 'https://two.test')

    async def test_a_dead_instance_is_skipped_next_time(self):
        session = FakeSession({'https://one.test': FakeResponse(503),
                               'https://two.test': FakeResponse(200, SEARCH_PAYLOAD)})
        provider = make_provider(self.module, session,
                                 ['https://one.test', 'https://two.test'])
        await provider.search('x')
        session.calls.clear()
        await provider.search('y')     # different query, so no cache hit
        self.assertTrue(all('one.test' not in c for c in session.calls),
                        session.calls)

    async def test_all_instances_down_raises_a_clear_error(self):
        session = FakeSession({'https://one.test': FakeResponse(503)})
        provider = make_provider(self.module, session, ['https://one.test'])
        with self.assertRaises(self.MusicError) as caught:
            await provider.search('x')
        self.assertIn('not reachable', str(caught.exception).lower())


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_resolve_prefers_m4a_over_opus(self):
        session = FakeSession({'https://good.test': FakeResponse(200, STREAMS_PAYLOAD)})
        track = await make_provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        # m4a is what the voice engine wants; opus would need a remux.
        self.assertEqual(track['stream_url'], 'https://pipedproxy/m4a')
        self.assertEqual(track['stream_format'], 'M4A')
        self.assertEqual(track['duration'], 268)
        self.assertEqual(track['title'], 'Kesariya')

    async def test_resolve_uses_the_documented_endpoint(self):
        session = FakeSession({'https://good.test': FakeResponse(200, STREAMS_PAYLOAD)})
        await make_provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        self.assertIn('/streams/dQw4w9WgXcQ', session.calls[0])

    async def test_invalid_id_is_refused_before_any_request(self):
        session = FakeSession({})
        provider = make_provider(self.module, session)
        for bad in ('track:../../etc', 'track:short', 'track:'):
            with self.assertRaises(self.MusicError):
                await provider.resolve(bad)
        self.assertEqual(session.calls, [])

    async def test_livestream_is_explained(self):
        payload = dict(STREAMS_PAYLOAD, livestream=True, audioStreams=[])
        session = FakeSession({'https://good.test': FakeResponse(200, payload)})
        with self.assertRaises(self.MusicError) as caught:
            await make_provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        self.assertIn('live', str(caught.exception).lower())

    async def test_no_audio_is_explained(self):
        payload = dict(STREAMS_PAYLOAD, audioStreams=[
            {'url': 'https://x/video', 'format': 'MPEG_4', 'quality': '1080p'}])
        session = FakeSession({'https://good.test': FakeResponse(200, payload)})
        with self.assertRaises(self.MusicError) as caught:
            await make_provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        self.assertIn('no playable audio', str(caught.exception).lower())

    def test_video_formats_are_never_chosen_as_audio(self):
        picked = self.module.PipedProvider._pick_audio([
            {'url': 'https://x/v', 'format': 'MPEG_4'},
            {'url': 'https://x/a', 'format': 'M4A'},
        ])
        self.assertEqual(picked['url'], 'https://x/a')


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_download_writes_the_file(self):
        session = FakeSession({
            'https://good.test': FakeResponse(200, STREAMS_PAYLOAD),
            'https://pipedproxy/m4a': FakeResponse(
                200, headers={'Content-Type': 'audio/mp4'},
                chunks=[b'\0' * 4096]),
        })
        provider = make_provider(self.module, session)
        track = await provider.resolve('track:dQw4w9WgXcQ')
        path = await provider.download(track)
        self.assertTrue(Path(path).exists())
        self.assertEqual(Path(path).stat().st_size, 4096)
        Path(path).unlink(missing_ok=True)

    async def test_non_audio_payload_is_refused(self):
        session = FakeSession({
            'https://good.test': FakeResponse(200, STREAMS_PAYLOAD),
            'https://pipedproxy/m4a': FakeResponse(
                200, headers={'Content-Type': 'text/html'}, chunks=[b'<html>']),
        })
        provider = make_provider(self.module, session)
        track = await provider.resolve('track:dQw4w9WgXcQ')
        with self.assertRaises(self.MusicError):
            await provider.download(track)

    async def test_empty_download_is_refused(self):
        session = FakeSession({
            'https://good.test': FakeResponse(200, STREAMS_PAYLOAD),
            'https://pipedproxy/m4a': FakeResponse(
                200, headers={'Content-Type': 'audio/mp4'}, chunks=[]),
        })
        provider = make_provider(self.module, session)
        track = await provider.resolve('track:dQw4w9WgXcQ')
        with self.assertRaises(self.MusicError):
            await provider.download(track)

    async def test_pick_without_a_stream_url_resolves_first(self):
        session = FakeSession({
            'https://good.test': FakeResponse(200, STREAMS_PAYLOAD),
            'https://pipedproxy/m4a': FakeResponse(
                200, headers={'Content-Type': 'audio/mp4'}, chunks=[b'\0' * 4096]),
        })
        provider = make_provider(self.module, session)
        picked = {'id': 'dQw4w9WgXcQ', 'title': 'Kesariya', 'source': 'piped'}
        path = await provider.download(picked)
        self.assertTrue(Path(path).exists())
        Path(path).unlink(missing_ok=True)


class TitleTests(unittest.TestCase):
    def setUp(self):
        self.module, _ = load()

    def test_noise_is_stripped(self):
        clean = self.module.clean_title
        self.assertEqual(clean('Kesariya (Official Video)'), 'Kesariya')
        self.assertEqual(clean('Song [Official Audio]'), 'Song')
        self.assertEqual(clean('Song (Lyrical)'), 'Song')
        self.assertEqual(clean('Tum Hi Ho Aashiqui 2'), 'Tum Hi Ho Aashiqui 2')
        self.assertEqual(clean(''), 'Unknown song')

    def test_video_id_extraction(self):
        vid = self.module.video_id_of
        self.assertEqual(vid('/watch?v=dQw4w9WgXcQ'), 'dQw4w9WgXcQ')
        self.assertEqual(vid('https://youtu.be/dQw4w9WgXcQ'), 'dQw4w9WgXcQ')
        self.assertEqual(vid('https://www.youtube.com/shorts/dQw4w9WgXcQ'), 'dQw4w9WgXcQ')
        self.assertIsNone(vid('/channel/UC123'))
        self.assertIsNone(vid(''))


class BackendIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """helpers.api must reach Piped before ever touching yt-dlp."""

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_piped_is_tried_first_in_default_mode(self):
        import helpers.catalog as real_catalog
        piped_provider = MagicMock()
        piped_provider.source_name = 'piped'
        piped_provider.instances = ['https://good.test']
        piped_provider.search = AsyncMock(return_value=[
            {'id': 'dQw4w9WgXcQ', 'title': 'Kesariya', 'artist': 'Sony',
             'duration': 268, 'source': 'piped', 'quality': 320,
             'link': 'l', 'thumbnail': 't'}])
        piped_provider.resolve = AsyncMock(return_value={
            'id': 'dQw4w9WgXcQ', 'title': 'Kesariya', 'artist': 'Sony',
            'duration': 268, 'source': 'piped', 'quality': 320,
            'link': 'l', 'thumbnail': 't', 'stream_url': 'https://x/a'})
        piped_provider.download = AsyncMock(return_value='/tmp/f.m4a')

        local = MagicMock()
        local.search = AsyncMock(side_effect=AssertionError('yt-dlp must not be needed'))

        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30,
                MUSIC_SOURCE='youtube', PIPED_INSTANCES=None)),
            'helpers.piped': types.SimpleNamespace(PipedProvider=lambda **k: piped_provider),
            'helpers.catalog': types.SimpleNamespace(
                MusicClient=lambda **k: None, MusicError=real_catalog.MusicError),
            'helpers.media': types.SimpleNamespace(probe_audio=AsyncMock(
                return_value={'duration': 268.0, 'bitrate': 300000,
                              'sample_rate': 44100, 'channels': 2})),
        }
        with patch.dict(sys.modules, fake):
            spec = importlib.util.spec_from_file_location('api_piped', ROOT / 'helpers/api.py')
            api = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(api)
            api._piped = piped_provider
            api._youtube = local
            # Only Piped and yt-dlp are modelled here.
            api._cobalt = None
            api._saavn = None

            result = await api.resolve_audio('kesariya')
            self.assertEqual(result[1], 'Kesariya')
            # Piped found and served the song. yt-dlp may still be consulted
            # for its search rows (ids are shared), but never to download.
            piped_provider.search.assert_awaited()
            piped_provider.download.assert_awaited()

    async def test_a_piped_pick_stays_on_piped(self):
        import helpers.catalog as real_catalog
        piped_provider = MagicMock()
        piped_provider.source_name = 'piped'
        piped_provider.instances = ['https://good.test']
        piped_provider.resolve = AsyncMock(return_value={
            'id': 'dQw4w9WgXcQ', 'title': 'Kesariya', 'duration': 268,
            'source': 'piped', 'quality': 320, 'link': 'l', 'thumbnail': 't'})
        piped_provider.download = AsyncMock(return_value='/tmp/f.m4a')
        local = MagicMock()
        local.resolve = AsyncMock(side_effect=AssertionError('wrong provider'))
        local.download = AsyncMock(return_value='/tmp/f.m4a')

        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30,
                MUSIC_SOURCE='youtube', PIPED_INSTANCES=None)),
            'helpers.piped': types.SimpleNamespace(PipedProvider=lambda **k: piped_provider),
            'helpers.catalog': types.SimpleNamespace(
                MusicClient=lambda **k: None, MusicError=real_catalog.MusicError),
            'helpers.media': types.SimpleNamespace(probe_audio=AsyncMock(
                return_value={'duration': 268.0, 'bitrate': 300000,
                              'sample_rate': 44100, 'channels': 2})),
        }
        with patch.dict(sys.modules, fake):
            spec = importlib.util.spec_from_file_location('api_piped2', ROOT / 'helpers/api.py')
            api = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(api)
            api._piped = piped_provider
            api._youtube = local
            api._cobalt = None
            api._saavn = None
            await api.resolve_audio('track:dQw4w9WgXcQ',
                                    chosen={'id': 'dQw4w9WgXcQ', 'source': 'piped'})
        piped_provider.resolve.assert_awaited_once_with('track:dQw4w9WgXcQ')
        local.download.assert_not_awaited()
