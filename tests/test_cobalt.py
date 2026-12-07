"""The cobalt provider, driven by responses matching docs/api.md."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


def load():
    import helpers.catalog as real_catalog
    with patch.dict(sys.modules, {'helpers.catalog': types.SimpleNamespace(
            MusicError=real_catalog.MusicError)}):
        spec = importlib.util.spec_from_file_location('cobalt_mod',
                                                      ROOT / 'helpers/cobalt.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, real_catalog.MusicError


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
    def __init__(self, post=None, get=None):
        self._post = post or {}
        self._get = get or {}
        self.posts = []
        self.gets = []
        self.closed = False

    def post(self, url, json=None, headers=None):
        self.posts.append((url, json, headers))
        for host, factory in self._post.items():
            if url.startswith(host):
                return factory() if callable(factory) else factory
        return FakeResponse(500)

    def get(self, url, allow_redirects=True, headers=None):
        self.gets.append(url)
        for host, factory in self._get.items():
            if url.startswith(host):
                return factory() if callable(factory) else factory
        return FakeResponse(500)

    async def close(self):
        self.closed = True


def provider(module, session, instances=None, api_key=''):
    p = module.CobaltProvider(directory='/tmp', quality=320, max_mb=40,
                              instances=instances or ['https://co.test'],
                              api_key=api_key)
    p.session = session
    return p


class RequestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_tunnel_status_yields_a_stream_url(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'tunnel', 'url': 'https://co.test/tunnel/abc',
            'filename': 'Kesariya (Official Video).mp3'})})
        track = await provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        self.assertEqual(track['stream_url'], 'https://co.test/tunnel/abc')
        self.assertEqual(track['source'], 'cobalt')
        self.assertEqual(track['id'], 'dQw4w9WgXcQ')

    async def test_redirect_status_is_accepted(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'redirect', 'url': 'https://cdn/x.mp3', 'filename': 'song.mp3'})})
        track = await provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        self.assertEqual(track['stream_url'], 'https://cdn/x.mp3')

    async def test_local_processing_uses_the_first_tunnel(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'local-processing', 'type': 'audio',
            'tunnel': ['https://co.test/t/1', 'https://co.test/t/2'],
            'output': {'filename': 'Song.mp3'}})})
        track = await provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        self.assertEqual(track['stream_url'], 'https://co.test/t/1')

    async def test_request_uses_the_documented_body(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'tunnel', 'url': 'https://co.test/t'})})
        await provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        _, body, headers = session.posts[0]
        self.assertEqual(body['downloadMode'], 'audio')
        self.assertEqual(body['audioFormat'], 'mp3')
        self.assertEqual(body['audioBitrate'], '320')
        self.assertEqual(body['url'], 'https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        self.assertEqual(headers['Accept'], 'application/json')
        self.assertEqual(headers['Content-Type'], 'application/json')

    async def test_api_key_is_sent_when_configured(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'tunnel', 'url': 'https://co.test/t'})})
        await provider(self.module, session, api_key='secret-key').resolve(
            'track:dQw4w9WgXcQ')
        _, _, headers = session.posts[0]
        self.assertEqual(headers['Authorization'], 'Api-Key secret-key')

    async def test_no_api_key_header_by_default(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'tunnel', 'url': 'https://co.test/t'})})
        await provider(self.module, session).resolve('track:dQw4w9WgXcQ')
        _, _, headers = session.posts[0]
        self.assertNotIn('Authorization', headers)

    async def test_invalid_id_never_reaches_the_network(self):
        session = FakeSession()
        p = provider(self.module, session)
        for bad in ('track:../../etc', 'track:short', 'track:'):
            with self.assertRaises(self.MusicError):
                await p.resolve(bad)
        self.assertEqual(session.posts, [])

    async def test_error_status_is_reported(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'error', 'error': {'code': 'content.video.unavailable'}})})
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).resolve('track:dQw4w9WgXcQ')

    async def test_picker_status_is_reported(self):
        session = FakeSession(post={'https://co.test': FakeResponse(200, {
            'status': 'picker', 'picker': []})})
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).resolve('track:dQw4w9WgXcQ')


class FailoverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_next_instance_is_tried(self):
        session = FakeSession(post={
            'https://one.test': FakeResponse(503),
            'https://two.test': FakeResponse(200, {'status': 'tunnel',
                                                   'url': 'https://two.test/t'}),
        })
        p = provider(self.module, session, ['https://one.test', 'https://two.test'])
        track = await p.resolve('track:dQw4w9WgXcQ')
        self.assertEqual(track['stream_url'], 'https://two.test/t')

    async def test_dead_instance_is_skipped_afterwards(self):
        session = FakeSession(post={
            'https://one.test': FakeResponse(503),
            'https://two.test': FakeResponse(200, {'status': 'tunnel',
                                                   'url': 'https://two.test/t'}),
        })
        p = provider(self.module, session, ['https://one.test', 'https://two.test'])
        await p.resolve('track:dQw4w9WgXcQ')
        session.posts.clear()
        await p.resolve('track:aB3_-xyz123')
        self.assertTrue(all('one.test' not in u for u, _, _ in session.posts))

    async def test_all_down_raises_the_reported_message(self):
        session = FakeSession(post={'https://one.test': FakeResponse(503)})
        p = provider(self.module, session, ['https://one.test'])
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:dQw4w9WgXcQ')
        self.assertIn('not reachable', str(caught.exception).lower())


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    def build(self, chunks, content_type='audio/mpeg'):
        session = FakeSession(
            post={'https://co.test': FakeResponse(200, {
                'status': 'tunnel', 'url': 'https://co.test/t', 'filename': 'S.mp3'})},
            get={'https://co.test/t': FakeResponse(
                200, headers={'Content-Type': content_type}, chunks=chunks)})
        return provider(self.module, session), session

    async def test_file_is_written(self):
        p, _ = self.build([b'\0' * 4096])
        track = await p.resolve('track:dQw4w9WgXcQ')
        path = await p.download(track)
        self.assertTrue(Path(path).exists())
        self.assertEqual(Path(path).stat().st_size, 4096)
        Path(path).unlink(missing_ok=True)

    async def test_non_audio_is_refused(self):
        p, _ = self.build([b'<html>'], content_type='text/html')
        track = await p.resolve('track:dQw4w9WgXcQ')
        with self.assertRaises(self.MusicError):
            await p.download(track)

    async def test_empty_file_is_refused(self):
        p, _ = self.build([])
        track = await p.resolve('track:dQw4w9WgXcQ')
        with self.assertRaises(self.MusicError):
            await p.download(track)

    async def test_search_is_deliberately_empty(self):
        # cobalt has no search endpoint; inventing ids would be worse.
        p, _ = self.build([b'\0' * 4096])
        self.assertEqual(await p.search('anything'), [])


class TitleTests(unittest.TestCase):
    def setUp(self):
        self.module, _ = load()

    def test_clean(self):
        self.assertEqual(self.module.clean_title('Kesariya (Official Video)'), 'Kesariya')
        self.assertEqual(self.module.clean_title('Song [Audio]'), 'Song')
        self.assertEqual(self.module.clean_title(''), 'Unknown song')

    def test_video_id(self):
        vid = self.module.video_id_of
        self.assertEqual(vid('https://youtu.be/dQw4w9WgXcQ'), 'dQw4w9WgXcQ')
        self.assertEqual(vid('https://www.youtube.com/watch?v=dQw4w9WgXcQ'), 'dQw4w9WgXcQ')
        self.assertIsNone(vid('https://example.com/x'))


class CrossProviderTests(unittest.IsolatedAsyncioTestCase):
    """cobalt has no search, so ids come from another provider."""

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_id_found_elsewhere_is_downloaded_by_cobalt(self):
        import helpers.catalog as real_catalog
        import importlib.util
        from pathlib import Path

        cobalt_provider = MagicMock()
        cobalt_provider.source_name = 'cobalt'
        cobalt_provider.instances = ['https://co.test']
        cobalt_provider.search = AsyncMock(return_value=[])   # no search
        cobalt_provider.resolve = AsyncMock(return_value={
            'id': 'dQw4w9WgXcQ', 'title': 'Kesariya', 'duration': 0,
            'source': 'cobalt', 'quality': 320, 'link': 'l', 'thumbnail': 't'})
        cobalt_provider.download = AsyncMock(return_value='/tmp/f.mp3')

        finder = MagicMock()
        finder.source_name = 'piped'
        finder.search = AsyncMock(return_value=[{
            'id': 'dQw4w9WgXcQ', 'title': 'Kesariya', 'artist': 'X',
            'duration': 268, 'source': 'piped', 'quality': 320,
            'link': 'l', 'thumbnail': 't'}])
        finder.resolve = AsyncMock(side_effect=self.MusicError('piped down'))
        finder.download = AsyncMock(side_effect=self.MusicError('piped down'))

        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30,
                MUSIC_SOURCE='youtube', PIPED_INSTANCES=None,
                COBALT_INSTANCES=None, COBALT_API_KEY='', SAAVN_API_URL='')),
            'helpers.piped': types.SimpleNamespace(
                PipedProvider=lambda **k: finder),
            'helpers.cobalt': types.SimpleNamespace(
                CobaltProvider=lambda **k: cobalt_provider),
            'helpers.saavn_api': types.SimpleNamespace(
                SaavnApiProvider=lambda **k: None),
            'helpers.catalog': types.SimpleNamespace(
                MusicClient=lambda **k: None, MusicError=real_catalog.MusicError),
            'helpers.media': types.SimpleNamespace(probe_audio=AsyncMock(
                return_value={'duration': 268.0, 'bitrate': 300000,
                              'sample_rate': 44100, 'channels': 2})),
        }
        with patch.dict(sys.modules, fake):
            spec = importlib.util.spec_from_file_location(
                'api_cross', Path(__file__).resolve().parents[1] / 'helpers/api.py')
            api = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(api)
            api._piped = finder
            api._cobalt = cobalt_provider
            api._youtube = None
            api._saavn = None

            result = await api.resolve_audio('kesariya')
        self.assertEqual(result[1], 'Kesariya')
        # Piped found the id; cobalt produced the audio.
        finder.search.assert_awaited()
        cobalt_provider.download.assert_awaited()

