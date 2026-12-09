"""The presentation layer: panels exist, cards render, nothing leaks."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'assets'

# Every panel a command can attach.
PANELS = (
    'sana-start.png', 'sana-help.png', 'sana-ping.png', 'sana-playing.png',
    'sana-queue.png', 'sana-voicecheck.png', 'sana-owner.png',
)


class AssetTests(unittest.TestCase):
    def test_every_panel_exists_and_is_a_real_png(self):
        for name in PANELS:
            path = ASSETS / name
            self.assertTrue(path.is_file(), f'missing panel art: {name}')
            head = path.read_bytes()[:8]
            self.assertEqual(head, b'\x89PNG\r\n\x1a\n',
                             f'{name} is not a PNG')
            self.assertGreater(path.stat().st_size, 10_000,
                               f'{name} looks truncated')

    def test_panel_art_is_a_consistent_size(self):
        from PIL import Image
        sizes = set()
        for name in PANELS:
            with Image.open(ASSETS / name) as image:
                sizes.add(image.size)
        self.assertEqual(sizes, {(1280, 720)},
                         'panels must share one aspect ratio for the card grid')

    def test_the_lounge_fallback_exists(self):
        # helpers/artwork.py falls back to this when a cover cannot be fetched.
        self.assertTrue((ASSETS / 'lounge.jpg').is_file())

    def test_the_builder_regenerates_the_panels(self):
        """The art must be reproducible from the repo, not just committed."""
        source = (ROOT / 'scripts/build_panels.py').read_text(encoding='utf-8')
        for builder in ('build_now_playing', 'build_queue', 'build_voicecheck',
                        'build_owner'):
            self.assertIn(f'def {builder}(', source)
            self.assertIn(builder, source.split('__main__')[1],
                          f'{builder} is not run by the script')


class CardTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            'style_under_test', ROOT / 'helpers/style.py')
        self.style = importlib.util.module_from_spec(spec)
        fake = {
            'helpers.version': types.SimpleNamespace(
                VERSION='1.0.0', STYLED_NAME='SANA X MUSIC'),
            'helpers.identity': types.SimpleNamespace(
                owner_display_name=lambda: 'Boss',
                owner_username=lambda: '@boss'),
        }
        with patch.dict(sys.modules, fake):
            spec.loader.exec_module(self.style)

    def test_a_card_escapes_the_title(self):
        text = self.style.card('<script>', 'body')
        self.assertIn('&lt;script&gt;', text)
        self.assertNotIn('<script>', text)

    def test_a_card_carries_the_footer(self):
        text = self.style.card('Title', 'Body', 'a note')
        self.assertIn('SANA X MUSIC', text)
        self.assertIn('a note', text)

    def test_the_track_card_names_the_requester(self):
        text = self.style.track_card(
            {'title': 'Kesariya', 'duration': '4:28',
             'requested_by': 'Boss', 'is_owner': True})
        self.assertIn('Kesariya', text)
        self.assertIn('Boss', text)
        self.assertIn('Owner’s selection', text)

    def test_a_queued_track_shows_its_position(self):
        text = self.style.track_card(
            {'title': 'Next', 'duration': '3:00',
             'requested_by': 'Someone', 'is_owner': False}, position=2)
        self.assertIn('Next in line', text)
        self.assertIn('02', text)

    def test_the_guide_landing_page_offers_every_section(self):
        # The landing page is a menu; the section copy lives in the pages it
        # links to, so this asserts the buttons rather than the prose.
        text, keyboard = self.style.help_screen(None)
        self.assertIn('Guide', text)
        labels = ' '.join(button.text for row in keyboard.inline_keyboard
                          for button in row)
        for section in ('Discover', 'Playback', 'Queue', 'Setup'):
            self.assertIn(section, labels)


class NowPlayingTests(unittest.TestCase):
    """helpers.player.now_playing drives the /now card."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            'player_under_test', ROOT / 'helpers/player.py')
        self.module = importlib.util.module_from_spec(spec)
        # player.py pulls a lot in at import time; only the names that are
        # actually used matter for these tests.
        fake = {
            'helpers.queue': types.SimpleNamespace(
                queues={}, chat_locks={}, repeat_modes={},
                stop_playback=None, mark_active=None, advance_queue=None),
            'core.clients': types.SimpleNamespace(
                bot=types.SimpleNamespace(), voice=types.SimpleNamespace()),
            'helpers.errors': types.SimpleNamespace(
                MusicError=type('MusicError', (Exception,), {})),
            'helpers.media': types.SimpleNamespace(validate_audio=None),
            'helpers.style': types.SimpleNamespace(
                track_card=lambda *a, **k: ''),
            'helpers.artwork': types.SimpleNamespace(
                artwork_for=None, background_notice=None),
        }
        with patch.dict(sys.modules, fake):
            spec.loader.exec_module(self.module)

    def test_nothing_playing_is_a_sentence(self):
        track, detail = self.module.now_playing(-1001)
        self.assertIsNone(track)
        self.assertIn('Nothing is playing', detail)

    def test_the_current_track_reports_duration_and_requester(self):
        self.module.queues[-1001] = [
            {'title': 'Kesariya', 'duration': '4:28', 'requested_by': 'Boss'},
            {'title': 'Next', 'duration': '3:00'},
        ]
        track, detail = self.module.now_playing(-1001)
        self.assertEqual(track['title'], 'Kesariya')
        self.assertIn('4:28', detail)
        self.assertIn('Boss', detail)
        self.assertIn('1 track waiting', detail)

    def test_several_queued_tracks_are_pluralised(self):
        self.module.queues[-1002] = [
            {'title': 'A', 'duration': '1:00'},
            {'title': 'B', 'duration': '2:00'},
            {'title': 'C', 'duration': '3:00'},
        ]
        _, detail = self.module.now_playing(-1002)
        self.assertIn('2 tracks waiting', detail)

    def test_an_empty_queue_after_the_current_track_says_so(self):
        self.module.queues[-1003] = [{'title': 'Only', 'duration': '1:00'}]
        _, detail = self.module.now_playing(-1003)
        self.assertIn('Nothing queued', detail)
