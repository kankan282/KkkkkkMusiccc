"""The saavn.dev provider: the source that still works when YouTube is down."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


def load():
    import helpers.catalog as real_catalog
    with patch.dict(sys.modules, {'helpers.catalog': types.SimpleNamespace(
            MusicError=real_catalog.MusicError)}):
        spec = importlib.util.spec_from_file_location('saavn_mod',
                                                      ROOT / 'helpers/saavn_api.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, real_catalog.MusicError


SONG = {
    'id': 'wOTPo9Mc', 'name': 'Dilbar (From "Satyameva Jayate")',
    'duration': 200, 'year': '2018', 'playCount': 1234,
    'url': 'https://www.jiosaavn.com/song/dilbar/xyz',
    'image': [{'quality': '50x50', 'url': 'https://img/50.jpg'},
              {'quality': '500x500', 'url': 'https://img/500.jpg'}],
    'artists': {'primary': [{'name': 'Neha Kakkar'}, {'name': 'Dhvani Bhanushali'}],
                'all': [], 'featured': []},
    'album': {'name': 'Satyameva Jayate'},
    'downloadUrl': [
        {'quality': '96kbps', 'url': 'https://cdn/..._96.mp4'},
        {'quality': '320kbps', 'url': 'https://cdn/..._320.mp4'},
        {'quality': '160kbps', 'url': 'https://cdn/..._160.mp4'},
    ],
}

SEARCH = {'success': True, 'data': {'total': 1, 'start': 1, 'results': [SONG]}}
DETAILS = {'success': True, 'data': [SONG]}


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
    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []
        self.closed = False

    def get(self, url, allow_redirects=True):
        self.calls.append(url)
        for prefix, factory in self.routes.items():
            if url.startswith(prefix):
                return factory() if callable(factory) else factory
        return FakeResponse(404)

    async def close(self):
        self.closed = True


def provider(module, session, base='https://saavn.test'):
    p = module.SaavnApiProvider(directory='/tmp', quality=320, max_mb=40,
                                base_url=base)
    p.session = session
    return p


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_results_are_mapped(self):
        session = FakeSession({'https://saavn.test/api/search/songs':
                               FakeResponse(200, SEARCH)})
        tracks = await provider(self.module, session).search('dilbar')
        self.assertEqual(len(tracks), 1)
        track = tracks[0]
        self.assertEqual(track['id'], 'wOTPo9Mc')
        self.assertEqual(track['source'], 'saavnapi')
        self.assertEqual(track['duration'], 200)
        self.assertEqual(track['artist'], 'Neha Kakkar, Dhvani Bhanushali')
        self.assertEqual(track['album'], 'Satyameva Jayate')
        self.assertEqual(track['thumbnail'], 'https://img/500.jpg')

    async def test_best_download_url_is_chosen(self):
        session = FakeSession({'https://saavn.test/api/search/songs':
                               FakeResponse(200, SEARCH)})
        track = (await provider(self.module, session).search('dilbar'))[0]
        self.assertEqual(track['stream_url'], 'https://cdn/..._320.mp4')
        self.assertEqual(track['quality'], 320)

    async def test_title_noise_is_cleaned(self):
        session = FakeSession({'https://saavn.test/api/search/songs':
                               FakeResponse(200, SEARCH)})
        track = (await provider(self.module, session).search('dilbar'))[0]
        self.assertEqual(track['title'], 'Dilbar')

    async def test_endpoint_and_limit(self):
        session = FakeSession({'https://saavn.test/api/search/songs':
                               FakeResponse(200, SEARCH)})
        await provider(self.module, session).search('dilbar', 5)
        self.assertIn('/api/search/songs?query=dilbar&limit=5', session.calls[0])

    async def test_flat_payloads_are_tolerated(self):
        # Older builds returned data as a bare list.
        session = FakeSession({'https://saavn.test/api/search/songs':
                               FakeResponse(200, {'success': True, 'data': [SONG]})})
        tracks = await provider(self.module, session).search('dilbar')
        self.assertEqual(len(tracks), 1)

    async def test_failure_is_a_music_error(self):
        session = FakeSession({'https://saavn.test': FakeResponse(500)})
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).search('dilbar')

    async def test_unsuccessful_payload_is_rejected(self):
        session = FakeSession({'https://saavn.test/api/search/songs':
                               FakeResponse(200, {'success': False, 'message': 'nope'})})
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).search('dilbar')

    async def test_search_is_cached(self):
        session = FakeSession({'https://saavn.test/api/search/songs':
                               FakeResponse(200, SEARCH)})
        p = provider(self.module, session)
        await p.search('dilbar')
        await p.search('dilbar')
        self.assertEqual(len(session.calls), 1)


class ResolveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_track_id_resolves_with_urls(self):
        session = FakeSession({'https://saavn.test/api/songs/wOTPo9Mc':
                               FakeResponse(200, DETAILS)})
        track = await provider(self.module, session).resolve('track:wOTPo9Mc')
        self.assertEqual(track['id'], 'wOTPo9Mc')
        self.assertEqual(track['stream_url'], 'https://cdn/..._320.mp4')

    async def test_invalid_id_is_refused_before_the_network(self):
        session = FakeSession()
        p = provider(self.module, session)
        with self.assertRaises(self.MusicError):
            await p.resolve('track:../etc/passwd')
        self.assertEqual(session.calls, [])

    async def test_text_query_searches_then_resolves(self):
        session = FakeSession({
            'https://saavn.test/api/search/songs': FakeResponse(200, SEARCH),
            'https://saavn.test/api/songs/wOTPo9Mc': FakeResponse(200, DETAILS),
        })
        track = await provider(self.module, session).resolve('dilbar')
        self.assertEqual(track['id'], 'wOTPo9Mc')
        self.assertTrue(any('/api/songs/wOTPo9Mc' in c for c in session.calls))


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    def build(self, chunks, content_type='audio/mp4'):
        session = FakeSession({
            'https://saavn.test/api/songs/wOTPo9Mc': FakeResponse(200, DETAILS),
            'https://cdn/..._320.mp4': FakeResponse(
                200, headers={'Content-Type': content_type}, chunks=chunks),
        })
        return provider(self.module, session)

    async def test_file_is_written(self):
        p = self.build([b'\0' * 4096])
        track = await p.resolve('track:wOTPo9Mc')
        path = await p.download(track)
        self.assertTrue(Path(path).exists())
        self.assertEqual(Path(path).stat().st_size, 4096)
        Path(path).unlink(missing_ok=True)

    async def test_non_audio_is_refused(self):
        p = self.build([b'<html>'], content_type='text/html')
        track = await p.resolve('track:wOTPo9Mc')
        with self.assertRaises(self.MusicError):
            await p.download(track)

    async def test_empty_download_is_refused(self):
        p = self.build([])
        track = await p.resolve('track:wOTPo9Mc')
        with self.assertRaises(self.MusicError):
            await p.download(track)


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.module, _ = load()

    def test_quality_from_url(self):
        self.assertEqual(self.module._quality_of('https://cdn/x_320.mp4'), 320)
        self.assertEqual(self.module._quality_of('https://cdn/x_96.mp4'), 96)
        self.assertEqual(self.module._quality_of('https://cdn/x.mp4'), 0)

    def test_clean_title(self):
        clean = self.module.clean_title
        self.assertEqual(clean('Dilbar (From "Satyameva Jayate")'), 'Dilbar')
        self.assertEqual(clean('Tum Hi Ho'), 'Tum Hi Ho')
        self.assertEqual(clean(''), 'Unknown song')

    def test_artist_object(self):
        self.assertEqual(
            self.module._artist({'artists': {'primary': [{'name': 'A'}, {'name': 'B'}]}}),
            'A, B')
        self.assertEqual(self.module._artist({'artists': [{'name': 'C'}]}), 'C')
        self.assertEqual(self.module._artist({'primaryArtists': 'D'}), 'D')
