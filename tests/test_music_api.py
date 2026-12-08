"""helpers/api.py: one source, and the rules around it."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
API_FILE = ROOT / 'helpers/api.py'


def build(fake_provider, **config):
    from helpers.errors import MusicError as real_error
    # Use the real id parser: a lax stand-in that accepted any long string
    # would silently treat "gulistaner morey" as a video id.
    from helpers.nexray import video_id as real_video_id
    cfg = dict(MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30,
               DOWNLOADER_API_URL='https://api.test')
    cfg.update(config)
    fake = {
        'config': types.SimpleNamespace(Config=types.SimpleNamespace(**cfg)),
        'helpers.errors': types.SimpleNamespace(MusicError=real_error),
        'helpers.nexray': types.SimpleNamespace(
            NexrayProvider=lambda **k: fake_provider,
            video_id=real_video_id),
        'helpers.media': types.SimpleNamespace(
            probe_audio=AsyncMock(return_value={'duration': 200.0, 'bitrate': 320000,
                                                'sample_rate': 44100, 'channels': 2})),
    }
    with patch.dict(sys.modules, fake):
        spec = importlib.util.spec_from_file_location('music_api', API_FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    # _quality_gate goes through this hook, so tests never shell out to ffprobe.
    module._probe_audio = fake['helpers.media'].probe_audio
    return module, fake_provider


def track(identifier='-6TOotp4-_A', quality=320, duration=200):
    return {'id': identifier, 'title': 'Gulistaner Morey', 'artist': 'Momtaz',
            'duration': duration, 'link': 'l', 'thumbnail': 't',
            'quality': quality, 'source': 'nexray'}


class FakeProvider:
    """Stand-in for NexrayProvider with every collaborator mockable.

    A class rather than a SimpleNamespace because a keyword argument named
    ``search`` cannot survive ``dict`` construction when the function itself
    is called ``fake(search=...)`` — the attributes are set explicitly instead.
    """

    def __init__(self, **overrides):
        self.configured = overrides.pop('configured', lambda: True)
        self.search = overrides.pop('search', AsyncMock(return_value=[track()]))
        self.resolve = overrides.pop('resolve', AsyncMock(return_value=track()))
        self.download = overrides.pop('download', AsyncMock(return_value='f.mp3'))
        self.close = overrides.pop('close', AsyncMock())
        self._looks_like_audio = overrides.pop(
            '_looks_like_audio', lambda url: str(url).endswith('.mp3'))
        self._last_error = overrides.pop('_last_error', '')
        for key, value in overrides.items():
            setattr(self, key, value)


def fake(**overrides):
    return FakeProvider(**overrides)


class ResolveTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_name_is_searched_then_downloaded(self):
        p = fake()
        module, p = build(p)
        path, title, duration, link, thumb = await module.resolve_audio('gulistaner morey')
        p.search.assert_awaited_once()
        p.download.assert_awaited()
        self.assertEqual(title, 'Gulistaner Morey')
        self.assertEqual(duration, '3:20')

    async def test_a_youtube_link_is_resolved_directly(self):
        p = fake()
        module, p = build(p)
        await module.resolve_audio('https://youtu.be/-6TOotp4-_A')
        p.search.assert_not_awaited()
        p.resolve.assert_awaited_once_with('https://youtu.be/-6TOotp4-_A')

    async def test_an_mp3_link_is_resolved_directly(self):
        p = fake()
        module, p = build(p)
        await module.resolve_audio('https://cdn.example/x.mp3')
        p.search.assert_not_awaited()
        p.resolve.assert_awaited_once_with('https://cdn.example/x.mp3')

    async def test_a_pick_is_fetched_by_id(self):
        p = fake()
        module, p = build(p)
        await module.resolve_audio('ignored text',
                                   chosen={'id': '-6TOotp4-_A', 'title': 'Gulistaner Morey'})
        p.resolve.assert_awaited_once_with('track:-6TOotp4-_A')
        p.search.assert_not_awaited()

    async def test_a_broken_pick_falls_back_to_the_next_search_hit(self):
        second = track('dQw4w9WgXcQ')
        p = fake()
        p.resolve = AsyncMock(side_effect=[
            __import__('helpers.errors', fromlist=['MusicError']).MusicError('video gone'),
            {'id': 'dQw4w9WgXcQ', 'title': 'Another', 'duration': 200,
             'link': 'l', 'thumbnail': 't', 'quality': 320},
        ])
        p.search = AsyncMock(return_value=[second])
        module, p = build(p)
        result = await module.resolve_audio('x', chosen={'id': '-6TOotp4-_A',
                                                         'title': 'Gulistaner Morey'})
        self.assertEqual(result[1], 'Another')
        p.search.assert_awaited_once()

    async def test_dead_results_are_skipped(self):
        from helpers.errors import MusicError
        p = fake()
        p.search = AsyncMock(return_value=[track('aaaaaaaaaaa'), track('bbbbbbbbbbb')])
        p.resolve = AsyncMock(side_effect=[MusicError('gone'), track('bbbbbbbbbbb')])
        module, p = build(p)
        result = await module.resolve_audio('a name')
        self.assertEqual(result[1], 'Gulistaner Morey')
        self.assertEqual(p.resolve.await_count, 2)

    async def test_every_result_failing_reports_the_first_reason(self):
        from helpers.errors import MusicError
        p = fake()
        p.search = AsyncMock(return_value=[track('aaaaaaaaaaa')])
        p.resolve = AsyncMock(side_effect=MusicError('That video is private.'))
        module, p = build(p)
        with self.assertRaises(MusicError) as caught:
            await module.resolve_audio('a name')
        self.assertIn('private', str(caught.exception).lower())

    async def test_no_results_is_a_clear_message(self):
        p = fake()
        p.search = AsyncMock(return_value=[])
        module, p = build(p)
        with self.assertRaises(Exception) as caught:
            await module.resolve_audio('nothing at all')
        self.assertIn('no song matched', str(caught.exception).lower())

    async def test_over_long_track_is_refused(self):
        p = fake(resolve=AsyncMock(return_value=track(duration=40 * 60)))
        module, p = build(p)
        with self.assertRaises(Exception) as caught:
            await module.resolve_audio('track:-6TOotp4-_A')
        self.assertIn('shorter', str(caught.exception).lower())
        p.download.assert_not_awaited()

    async def test_video_requests_are_refused(self):
        module, _ = build(fake())
        with self.assertRaises(Exception) as caught:
            await module.resolve_audio('x', _iv=True)
        self.assertIn('audio only', str(caught.exception).lower())

    async def test_missing_provider_is_explained(self):
        module, _ = build(None)
        with self.assertRaises(Exception) as caught:
            await module.resolve_audio('x')
        self.assertIn('not available', str(caught.exception).lower())


class QualityGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_pick_below_target_is_refused(self):
        from pathlib import Path
        from helpers.errors import MusicError
        target = Path('/tmp/quality_gate_test.mp3')
        target.write_bytes(b'\0' * 2048)
        p = fake(resolve=AsyncMock(return_value=track(quality=320)))
        module, p = build(p)
        async def slow_probe(path, limit=0):
            return {'duration': 200.0, 'bitrate': 96000,
                    'sample_rate': 44100, 'channels': 2}
        module._probe_audio = slow_probe
        with self.assertRaises(MusicError) as caught:
            await module._quality_gate(str(target), track(), 320, strict=True)
        self.assertIn('96 kbps', str(caught.exception))
        self.assertFalse(target.exists(), 'the shortfall file must be deleted')

    async def test_a_direct_request_keeps_playing_at_lower_quality(self):
        p = fake(quality=96)
        p.resolve = AsyncMock(return_value=track(quality=96))
        module, p = build(p)
        async def slow_probe(path, limit=0):
            return {'duration': 200.0, 'bitrate': 96000,
                    'sample_rate': 44100, 'channels': 2}
        module._probe_audio = slow_probe
        # strict=False is what a direct /play uses.
        info = await module._quality_gate('/tmp/whatever.mp3', track(quality=96),
                                         96, strict=False)
        self.assertEqual(info['bitrate'], 96000)


class ConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_is_configured_reflects_the_provider(self):
        module, p = build(fake(configured=lambda: False))
        self.assertFalse(module.is_configured())
        module, p = build(fake(configured=lambda: True))
        self.assertTrue(module.is_configured())

    async def test_disable_stops_network_use(self):
        module, p = build(fake())
        module.disable()
        module._provider = None
        self.assertIsNone(module.provider())

    async def test_the_url_never_appears_in_the_provider_module(self):
        """The base URL is configuration; no song or chat text carries it."""
        source = (ROOT / 'helpers/nexray.py').read_text(encoding='utf-8')
        self.assertNotIn('nexray.eu.cc', source,
                         'the API host must come from Config, never the source')
        self.assertNotIn('123tokyo', source)

