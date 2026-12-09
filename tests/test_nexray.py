"""The downloader API provider, driven by the documented response envelope."""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
API_LINK = 'https://cdn.example/media/gulistaner.mp3'

ENVELOPE = {
    'status': True,
    'author': '@nexray',
    'result': {
        'title': 'Gulistaner Morey (Official Music Video)',
        'quality': '320kbps',
        'url': API_LINK,
        'thumbnail': 'https://i.ytimg.com/vi/-6TOotp4-_A/hqdefault.jpg',
        'duration': 226,
    },
}


def load():
    """Import helpers/nexray.py with the real MusicError class."""
    from helpers.errors import MusicError as real_error
    with patch.dict(sys.modules, {'helpers.errors': types.SimpleNamespace(
            MusicError=real_error, DownloadError=real_error)}):
        spec = importlib.util.spec_from_file_location('nexray_mod',
                                                      ROOT / 'helpers/nexray.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, real_error


class Response:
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


class Session:
    def __init__(self, json_routes=None, audio_routes=None):
        self.json_routes = json_routes or {}
        self.audio_routes = audio_routes or {}
        self.calls = []
        self.closed = False

    def get(self, url, allow_redirects=True, timeout=None, headers=None):
        self.calls.append(url)
        for prefix, factory in self.json_routes.items():
            if url.startswith(prefix):
                return factory() if callable(factory) else factory
        for prefix, factory in self.audio_routes.items():
            if url.startswith(prefix):
                return factory() if callable(factory) else factory
        return Response(404)

    async def close(self):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def provider(module, session, base='https://api.test', quality=320,
             search_timeout=20, link_timeout=30):
    """A provider wired to the test session.

    ``endpoints`` is passed explicitly because the real provider appends the
    built-in public list, and a test must never reach it: the fake session
    would answer 404 and the failover would paper over a broken test.
    """
    from helpers.downloaders import Endpoint, _read_envelope
    endpoints = [] if base is None else [
        Endpoint('test', base, '/downloader/ytmp3?url={url}', _read_envelope,
                 '/search/youtube?q={q}')]
    p = module.NexrayProvider(directory='/tmp', quality=quality, max_mb=40,
                              base_url='', search_timeout=search_timeout,
                              link_timeout=link_timeout, endpoints=endpoints,
                              allow_direct=False)
    p.session = session
    return p


class LookupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_envelope_yields_the_mp3_link(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(200, ENVELOPE)})
        track = await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertEqual(track['stream_url'], API_LINK)
        self.assertEqual(track['id'], '-6TOotp4-_A')
        self.assertEqual(track['source'], 'nexray')

    async def test_title_noise_is_cleaned(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(200, ENVELOPE)})
        track = await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertEqual(track['title'], 'Gulistaner Morey')

    async def test_quality_is_read_from_the_string(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(200, ENVELOPE)})
        track = await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertEqual(track['quality'], 320)

    async def test_the_request_is_the_documented_url(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(200, ENVELOPE)})
        await provider(self.module, session).resolve('track:-6TOotp4-_A')
        call = session.calls[0]
        self.assertTrue(call.startswith('https://api.test/downloader/ytmp3?url='))
        # The watch URL must be percent-encoded so its ?v= is not swallowed.
        self.assertIn('%3A%2F%2F', call)
        self.assertIn('-6TOotp4-_A', call)

    async def test_a_youtube_link_resolves(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(200, ENVELOPE)})
        track = await provider(self.module, session).resolve(
            'https://youtu.be/-6TOotp4-_A?si=RDDtNahhDqjcSt8m')
        self.assertEqual(track['stream_url'], API_LINK)

    async def test_a_pasted_mp3_link_plays_directly(self):
        """The API's own link must work as a /play argument."""
        session = Session()
        link = ('https://pi.123tokyo.xyz/get.php/6/83/-6TOotp4-_A.mp3'
                '?n=Gulistaner%20Morey%20_%20Momtaz&uT=R')
        track = await provider(self.module, session).resolve(link)
        self.assertEqual(track['stream_url'], link)
        # No API call: the link is already the file.
        self.assertEqual(session.calls, [])

    async def test_pasted_link_title_comes_from_n_parameter(self):
        session = Session()
        link = ('https://pi.123tokyo.xyz/get.php/6/83/-6TOotp4-_A.mp3'
                '?n=Gulistaner%20Morey%20_%20Momtaz%20%26%20Ashraf')
        track = await provider(self.module, session).resolve(link)
        self.assertEqual(track['title'], 'Gulistaner Morey   Momtaz & Ashraf')

    async def test_flat_result_without_envelope(self):
        """Some builds return the result object at the top level."""
        payload = {'status': True, 'url': API_LINK, 'title': 'Song',
                   'quality': '192kbps'}
        session = Session({'https://api.test/downloader/ytmp3': Response(200, payload)})
        track = await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertEqual(track['stream_url'], API_LINK)

    async def test_alternate_key_names_are_accepted(self):
        payload = {'status': True,
                   'result': {'downloadUrl': API_LINK, 'title': 'Song'}}
        session = Session({'https://api.test/downloader/ytmp3': Response(200, payload)})
        track = await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertEqual(track['stream_url'], API_LINK)

    async def test_status_false_is_reported(self):
        payload = {'status': False, 'error': 'Video unavailable'}
        session = Session({'https://api.test/downloader/ytmp3': Response(200, payload)})
        with self.assertRaises(self.MusicError) as caught:
            await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertIn('unavailable', str(caught.exception).lower())

    async def test_private_video_message(self):
        payload = {'status': False, 'error': 'This video is private'}
        session = Session({'https://api.test/downloader/ytmp3': Response(200, payload)})
        with self.assertRaises(self.MusicError) as caught:
            await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertIn('private', str(caught.exception).lower())

    async def test_no_link_in_result_is_reported(self):
        payload = {'status': True, 'result': {'title': 'Song'}}
        session = Session({'https://api.test/downloader/ytmp3': Response(200, payload)})
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).resolve('track:-6TOotp4-_A')

    async def test_server_error_is_reported(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(503)})
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).resolve('track:-6TOotp4-_A')

    async def test_rate_limit_is_reported(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(429)})
        with self.assertRaises(self.MusicError) as caught:
            await provider(self.module, session).resolve('track:-6TOotp4-_A')
        self.assertIn('busy', str(caught.exception).lower())

    async def test_invalid_id_never_reaches_the_network(self):
        session = Session()
        p = provider(self.module, session)
        for bad in ('track:../../etc', 'track:short', 'track:'):
            with self.assertRaises(self.MusicError):
                await p.resolve(bad)
        self.assertEqual(session.calls, [])

    async def test_unconfigured_api_says_so(self):
        session = Session()
        p = provider(self.module, session, base='')
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:-6TOotp4-_A')
        self.assertIn('not configured', str(caught.exception).lower())

    async def test_plain_name_does_not_guess(self):
        """A name must be searched first; resolve() never invents a recording."""
        session = Session()
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).resolve('gulistaner morey')
        self.assertEqual(session.calls, [])

    async def test_non_audio_link_is_refused(self):
        session = Session()
        with self.assertRaises(self.MusicError):
            await provider(self.module, session).resolve('https://example.com/page.html')


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    def build(self, chunks, content_type='audio/mpeg'):
        session = Session(
            json_routes={'https://api.test/downloader/ytmp3': Response(200, ENVELOPE)},
            audio_routes={'https://cdn.example/': Response(
                200, headers={'Content-Type': content_type}, chunks=chunks)})
        return provider(self.module, session), session

    async def test_file_is_written(self):
        p, _ = self.build([b'\0' * 4096])
        track = await p.resolve('track:-6TOotp4-_A')
        path = await p.download(track)
        self.assertTrue(Path(path).exists())
        self.assertEqual(Path(path).stat().st_size, 4096)
        Path(path).unlink(missing_ok=True)

    async def test_non_audio_is_refused(self):
        p, _ = self.build([b'<html>'], content_type='text/html')
        track = await p.resolve('track:-6TOotp4-_A')
        with self.assertRaises(self.MusicError):
            await p.download(track)

    async def test_empty_download_is_refused(self):
        p, _ = self.build([])
        track = await p.resolve('track:-6TOotp4-_A')
        with self.assertRaises(self.MusicError):
            await p.download(track)

    async def test_expired_link_is_re_resolved_once(self):
        """A 403 on the CDN is retried after asking the API for a fresh link."""
        calls = {'n': 0}

        class Flaky(Session):
            def get(inner, url, allow_redirects=True, timeout=None, headers=None):
                inner.calls.append(url)
                if 'cdn.example' in url:
                    calls['n'] += 1
                    if calls['n'] == 1:
                        return Response(403)
                    return Response(200, headers={'Content-Type': 'audio/mpeg'},
                                    chunks=[b'\0' * 4096])
                return Response(200, ENVELOPE)

        p = provider(self.module, Flaky())
        track = await p.resolve('track:-6TOotp4-_A')
        path = await p.download(track)
        self.assertEqual(Path(path).stat().st_size, 4096)
        self.assertEqual(calls['n'], 2)
        Path(path).unlink(missing_ok=True)

    async def test_size_cap_is_enforced(self):
        p, _ = self.build([b'\0' * (2 * 1024 * 1024)])
        p.max_bytes = 1024 * 1024
        track = await p.resolve('track:-6TOotp4-_A')
        with self.assertRaises(self.MusicError) as caught:
            await p.download(track)
        self.assertIn('size limit', str(caught.exception).lower())


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.module, _ = load()

    def test_video_id(self):
        vid = self.module.video_id
        self.assertEqual(vid('-6TOotp4-_A'), '-6TOotp4-_A')
        self.assertEqual(vid('https://youtu.be/-6TOotp4-_A'), '-6TOotp4-_A')
        self.assertEqual(vid('https://www.youtube.com/watch?v=-6TOotp4-_A'),
                         '-6TOotp4-_A')
        self.assertEqual(vid('https://youtube.com/shorts/-6TOotp4-_A'),
                         '-6TOotp4-_A')
        self.assertIsNone(vid('https://example.com/x'))

    def test_clean_title(self):
        clean = self.module.clean_title
        self.assertEqual(clean('Kesariya (Official Video)'), 'Kesariya')
        self.assertEqual(clean('Song [Audio]'), 'Song')
        self.assertEqual(clean('Tum Hi Ho | Label'), 'Tum Hi Ho')
        self.assertEqual(clean(''), 'Unknown song')

    def test_audio_link_prefers_documented_keys(self):
        pick = self.module.NexrayProvider._audio_link
        self.assertEqual(pick({'url': API_LINK}), API_LINK)
        self.assertEqual(pick({'downloadUrl': API_LINK}), API_LINK)
        self.assertEqual(pick({'other': API_LINK}), API_LINK)
        self.assertIsNone(pick({'title': 'no link'}))

    def test_only_audio_links_are_accepted_as_links(self):
        looks = self.module.NexrayProvider._looks_like_audio
        self.assertTrue(looks(API_LINK))
        self.assertTrue(looks('https://rr1---sn.googlevideo.com/videoplayback?x=1'))
        self.assertFalse(looks('https://example.com/page.html'))
        self.assertFalse(looks('not a url'))


class NoLeakTests(unittest.IsolatedAsyncioTestCase):
    """The deployment's API address must never reach a chat-visible string."""

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_no_message_contains_the_base_url(self):
        markers = ('api.test', 'nexray.eu.cc', '123tokyo')
        session = Session({'https://api.test/downloader/ytmp3': Response(503)})
        p = provider(self.module, session)
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:-6TOotp4-_A')
        text = str(caught.exception)
        for marker in markers:
            self.assertNotIn(marker, text,
                             'a base URL leaked into a user-facing message')

    async def test_unconfigured_message_names_only_the_variable(self):
        session = Session()
        p = provider(self.module, session, base='')
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:-6TOotp4-_A')
        # The variable NAME is the fix, so it is the one thing worth naming.
        self.assertIn('not configured', str(caught.exception).lower())

    async def test_the_api_key_never_appears_in_a_message(self):
        session = Session({'https://api.test/downloader/ytmp3': Response(503)})
        p = provider(self.module, session)
        p.api_key = 'super-secret-key'
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:-6TOotp4-_A')
        self.assertNotIn('super-secret-key', str(caught.exception))


SEARCH_ENVELOPE = {
    'status': True,
    'result': [
        {'id': '-6TOotp4-_A', 'title': 'Gulistaner Morey (Official Video)',
         'channel': 'Soundtek', 'duration': '3:46', 'views': 1_200_000,
         'thumbnail': 'https://i.ytimg.com/vi/-6TOotp4-_A/hq.jpg'},
        {'id': 'dQw4w9WgXcQ', 'title': 'Another Song', 'channel': 'Label',
         'duration': '3:33'},
    ],
}


class ApiSearchTests(unittest.IsolatedAsyncioTestCase):
    """Search must go through the API first, not through yt-dlp.

    yt-dlp searches YouTube from this host, which is the block the API exists
    to avoid. Asking it first is what left /play stuck on "searching".
    """

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_api_results_are_used(self):
        session = Session({'https://api.test/search/youtube': Response(200, SEARCH_ENVELOPE)})
        tracks = await provider(self.module, session).search('gulistaner')
        self.assertEqual(len(tracks), 2)
        self.assertEqual(tracks[0]['id'], '-6TOotp4-_A')
        self.assertEqual(tracks[0]['title'], 'Gulistaner Morey')
        self.assertEqual(tracks[0]['artist'], 'Soundtek')
        self.assertEqual(tracks[0]['duration'], 226)  # "3:46" -> seconds

    async def test_the_search_endpoint_is_the_documented_one(self):
        session = Session({'https://api.test/search/youtube': Response(200, SEARCH_ENVELOPE)})
        await provider(self.module, session).search('gulistaner morey')
        call = session.calls[0]
        self.assertTrue(call.startswith('https://api.test/search/youtube?q='))
        self.assertIn('gulistaner%20morey', call)

    async def test_a_missing_thumbnail_falls_back_to_youtube(self):
        session = Session({'https://api.test/search/youtube': Response(200, SEARCH_ENVELOPE)})
        tracks = await provider(self.module, session).search('x')
        self.assertEqual(tracks[1]['thumbnail'],
                         'https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg')

    async def test_yt_dlp_is_not_touched_when_the_api_answers(self):
        session = Session({'https://api.test/search/youtube': Response(200, SEARCH_ENVELOPE)})
        p = provider(self.module, session)
        touched = []

        def spy(*a, **k):
            touched.append(True)
            return []
        p._search_blocking = spy
        tracks = await p.search('gulistaner')
        self.assertTrue(tracks)
        self.assertEqual(touched, [], 'yt-dlp ran even though the API answered')

    async def test_yt_dlp_answers_when_the_api_fails(self):
        session = Session({'https://api.test/search/youtube': Response(503)})
        p = provider(self.module, session)
        p._search_blocking = lambda q, n: [{
            'id': 'dQw4w9WgXcQ', 'title': 'Local', 'artist': 'A',
            'duration': 100, 'link': 'l', 'thumbnail': 't',
            'quality': 320, 'source': 'nexray'}]
        tracks = await p.search('x')
        self.assertEqual(tracks[0]['title'], 'Local')

    async def test_both_failing_raises_an_actionable_error(self):
        session = Session({'https://api.test/search/youtube': Response(503)})
        p = provider(self.module, session)

        def fail(*a, **k):
            raise self.MusicError('local failed')
        p._search_blocking = fail
        with self.assertRaises(self.MusicError):
            await p.search('x')

    async def test_flat_and_nested_payloads_both_parse(self):
        for payload in (
            {'status': True, 'data': SEARCH_ENVELOPE['result']},
            {'status': True, 'result': {'results': SEARCH_ENVELOPE['result']}},
        ):
            session = Session({'https://api.test/search/youtube': Response(200, payload)})
            tracks = await provider(self.module, session).search('x')
            self.assertEqual(len(tracks), 2, payload)

    async def test_unconfigured_api_cannot_search(self):
        session = Session()
        p = provider(self.module, session, base='')
        # Keep the fallback offline too, or the test hits real YouTube.
        p._search_blocking = lambda q, n: []
        with self.assertRaises(self.MusicError) as caught:
            await p.search('x')
        self.assertIn('not configured', str(caught.exception).lower())


class TimeoutTests(unittest.IsolatedAsyncioTestCase):
    """Nothing may hang: every network step is bounded."""

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_a_hanging_api_search_is_abandoned(self):
        async def never(*a, **k):
            await asyncio.sleep(3600)
        session = Session({'https://api.test/search/youtube': Response(200, SEARCH_ENVELOPE)})
        # A short search_timeout keeps the assertion fast; the point is that
        # the bound exists, not that it is 20 seconds.
        p = provider(self.module, session, search_timeout=0.2)
        p._search_api = never
        p._search_blocking = lambda q, n: []      # also empty, so it fails
        with self.assertRaises(self.MusicError):
            await p.search('x')

    async def test_a_hanging_link_lookup_is_abandoned(self):
        async def slow(*a, **k):
            await asyncio.sleep(3600)
        session = Session()
        p = provider(self.module, session, link_timeout=0.2)
        p._link_once = slow
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:-6TOotp4-_A')
        self.assertIn('did not answer', str(caught.exception).lower())


class FailoverTests(unittest.IsolatedAsyncioTestCase):
    """One unreachable host must not stop playback.

    The production failure was exactly this: the configured host was not
    routable from the deployment, every request failed, and /play ended at
    "Could not reach the music downloader" instead of a song.
    """

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    def _two_hosts(self, first, second):
        from helpers.downloaders import Endpoint, _read_envelope
        endpoints = [
            Endpoint('dead', 'https://dead.test', '/downloader/ytmp3?url={url}',
                     _read_envelope),
            Endpoint('live', 'https://live.test', '/downloader/ytmp3?url={url}',
                     _read_envelope),
        ]
        p = self.module.NexrayProvider(directory='/tmp', base_url='',
                                       endpoints=endpoints, link_timeout=1,
                                       allow_direct=False)
        p.session = Session({
            'https://dead.test': first,
            'https://live.test': second,
        })
        return p

    async def test_the_next_host_answers_when_the_first_is_unreachable(self):
        import aiohttp

        def unreachable():
            raise aiohttp.ClientConnectorError(None, OSError('no route'))

        p = self._two_hosts(unreachable, Response(200, ENVELOPE))
        track = await p.resolve('track:-6TOotp4-_A')
        self.assertEqual(track['stream_url'], API_LINK)

    async def test_the_next_host_answers_when_the_first_returns_502(self):
        p = self._two_hosts(Response(502), Response(200, ENVELOPE))
        track = await p.resolve('track:-6TOotp4-_A')
        self.assertEqual(track['stream_url'], API_LINK)
        self.assertEqual(track['quality'], 320)

    async def test_a_dead_host_is_skipped_on_the_next_request(self):
        import aiohttp

        def unreachable():
            raise aiohttp.ClientConnectorError(None, OSError('no route'))

        p = self._two_hosts(unreachable, Response(200, ENVELOPE))
        await p.resolve('track:-6TOotp4-_A')
        p.session.calls.clear()
        await p.resolve('track:dQw4w9WgXcQ')
        self.assertEqual(len(p.session.calls), 1, p.session.calls)
        self.assertTrue(p.session.calls[0].startswith('https://live.test/'))

    async def test_every_host_dead_says_so_once(self):
        import aiohttp

        def unreachable():
            raise aiohttp.ClientConnectorError(None, OSError('no route'))

        p = self._two_hosts(unreachable, unreachable)
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:-6TOotp4-_A')
        message = str(caught.exception).lower()
        self.assertIn('could not reach', message)
        # The operator-facing message must not become a hostname list.
        self.assertNotIn('dead.test', message)
        self.assertNotIn('live.test', message)

    async def test_healthcheck_names_the_host_that_answered(self):
        p = self._two_hosts(Response(502), Response(200, ENVELOPE))
        self.assertEqual(await p.healthcheck(), 'live')

    async def test_an_unknown_adapter_override_is_ignored(self):
        from helpers.downloaders import parse_endpoints
        parsed = parse_endpoints('nonsense=https://x.test,https://y.test')
        self.assertEqual([e.base for e in parsed], ['https://y.test'])

    async def test_a_known_adapter_override_keeps_its_reader(self):
        from helpers.downloaders import parse_endpoints
        parsed = parse_endpoints('yupra=https://mirror.test')
        self.assertEqual(parsed[0].read.__name__, '_read_success_data')
        self.assertEqual(parsed[0].url_for('V'),
                         'https://mirror.test/api/downloader/ytmp3?url=V')

    async def test_the_built_in_list_has_several_hosts(self):
        from helpers.downloaders import ENDPOINTS
        self.assertGreaterEqual(len(ENDPOINTS), 5)
        self.assertEqual(len({e.base for e in ENDPOINTS}), len(ENDPOINTS))


class DirectFallbackTests(unittest.IsolatedAsyncioTestCase):
    """When every API is down, the song still plays.

    The host list is an optimisation, not the only route to audio. This is
    the last resort and it is opt-in in tests, because a test must never
    reach YouTube itself.
    """

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    def _provider(self, allow_direct=True):
        from helpers.downloaders import Endpoint, _read_envelope
        endpoints = [Endpoint('dead', 'https://dead.test',
                              '/downloader/ytmp3?url={url}', _read_envelope)]
        p = self.module.NexrayProvider(directory='/tmp', base_url='',
                                       endpoints=endpoints, link_timeout=0.5,
                                       allow_direct=allow_direct)
        p.session = Session({'https://dead.test': Response(502)})
        return p

    async def test_direct_audio_is_used_when_every_api_is_down(self):
        p = self._provider()

        async def fake_direct(identifier):
            self.assertEqual(identifier, '-6TOotp4-_A')
            return ('https://rr1.googlevideo.com/audio?x=1', 'Gulistaner Morey',
                    '128kbps')

        p._direct_audio = fake_direct
        track = await p.resolve('track:-6TOotp4-_A')
        self.assertEqual(track['stream_url'], 'https://rr1.googlevideo.com/audio?x=1')
        self.assertEqual(track['title'], 'Gulistaner Morey')

    async def test_a_disabled_fallback_keeps_the_clear_error(self):
        p = self._provider(allow_direct=False)
        with self.assertRaises(self.MusicError) as caught:
            await p.resolve('track:-6TOotp4-_A')
        self.assertIn('offline', str(caught.exception).lower())

    async def test_the_fallback_is_not_asked_when_an_api_answers(self):
        from helpers.downloaders import Endpoint, _read_envelope
        endpoints = [Endpoint('live', 'https://api.test',
                              '/downloader/ytmp3?url={url}', _read_envelope)]
        p = self.module.NexrayProvider(directory='/tmp', base_url='',
                                       endpoints=endpoints, allow_direct=True)
        p.session = Session({'https://api.test': Response(200, ENVELOPE)})
        touched = []

        async def fake_direct(identifier):
            touched.append(identifier)
            return None

        p._direct_audio = fake_direct
        await p.resolve('track:-6TOotp4-_A')
        self.assertEqual(touched, [], 'direct fallback ran despite a working API')


class DirectDownloadTests(unittest.IsolatedAsyncioTestCase):
    """The file itself, when no API can supply it."""

    async def asyncSetUp(self):
        self.module, self.MusicError = load()

    async def test_a_failed_api_download_falls_back_to_a_local_file(self):
        import tempfile
        from pathlib import Path

        from helpers.downloaders import Endpoint, _read_envelope
        with tempfile.TemporaryDirectory() as folder:
            p = self.module.NexrayProvider(
                directory=folder, quality=320, base_url='',
                endpoints=[Endpoint('dead', 'https://dead.test',
                                    '/downloader/ytmp3?url={url}', _read_envelope)],
                allow_direct=True)
            p.session = Session({'https://dead.test': Response(502)})

            async def fake_direct(identifier, target):
                Path(target).write_bytes(b'\0' * 4096)
                return str(target)

            p._download_direct = fake_direct
            track = {'id': '-6TOotp4-_A', 'title': 'Gulistaner Morey',
                     'quality': 320, 'source': 'nexray'}
            path = await p.download(track)
            self.assertTrue(Path(path).exists())
            self.assertEqual(Path(path).name, 'nexray_-6TOotp4-_A.mp3')

    async def test_no_fallback_keeps_the_api_error(self):
        import tempfile

        from helpers.downloaders import Endpoint, _read_envelope
        with tempfile.TemporaryDirectory() as folder:
            p = self.module.NexrayProvider(
                directory=folder, base_url='',
                endpoints=[Endpoint('dead', 'https://dead.test',
                                    '/downloader/ytmp3?url={url}', _read_envelope)],
                allow_direct=False)
            p.session = Session({'https://dead.test': Response(502)})
            track = {'id': '-6TOotp4-_A', 'title': 'x', 'quality': 320}
            with self.assertRaises(self.MusicError) as caught:
                await p.download(track)
            self.assertIn('offline', str(caught.exception).lower())

    def test_media_headers_are_only_added_for_youtube_hosts(self):
        headers = self.module.NexrayProvider._media_headers
        self.assertEqual(headers('https://cdn.example/song.mp3'), {})
        direct = headers('https://rr1---sn-abc.googlevideo.com/videoplayback?x=1')
        self.assertIn('User-Agent', direct)
        self.assertEqual(direct['Range'], 'bytes=0-')
