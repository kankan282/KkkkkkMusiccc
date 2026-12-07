import contextlib
import io
import logging
import os
import sys
import types
import unittest
from unittest.mock import patch
from pyrogram.parser.html import HTML
from helpers.identity import is_owner, selection_name
from helpers.style import home, home_buttons, track_card
from helpers.terminal import banner, ConsoleFormatter

class IdentityTests(unittest.IsolatedAsyncioTestCase):
    def test_only_numeric_owner_id_gets_special_identity(self):
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(Config=types.SimpleNamespace(OWNER_ID=42, OWNER_NAME='Boss'))}):
            owner = types.SimpleNamespace(id=42, username='changed', first_name='Sana Boss')
            impostor = types.SimpleNamespace(id=7, username='fakeowner', first_name='Someone Else')
            self.assertTrue(is_owner(owner))
            self.assertFalse(is_owner(impostor))
            self.assertFalse(is_owner(None))
            self.assertIn('Owner', selection_name(owner))
            self.assertIn('Sana Boss', selection_name(owner))
            self.assertNotIn('Owner', selection_name(impostor))

    async def test_owner_cards_fit_telegram_captions(self):
        track = dict(title='<b>Song</b>' * 40, duration='4:00', requested_by='♛ Sana Boss · Owner', is_owner=True)
        for text in (home('SANA X MUSIC', owner=True), track_card(track)):
            parsed = await HTML(None).parse(text)
            self.assertLess(len(parsed['message'].encode('utf-16-le')) // 2, 1024)
            self.assertTrue('Welcome back,' in parsed['message'] or '♛ Sana Boss' in parsed['message'])

    def test_support_buttons_hidden_when_unset(self):
        keyboard = home_buttons('sanamusicbot', '', owner=False, channel='')
        urls = [b.url for row in keyboard.inline_keyboard for b in row if b.url]
        self.assertEqual(urls, ['https://t.me/sanamusicbot?startgroup=true'])
        keyboard = home_buttons('sanamusicbot', 'https://t.me/support', channel='https://t.me/channel')
        urls = [b.url for row in keyboard.inline_keyboard for b in row if b.url]
        self.assertIn('https://t.me/support', urls)
        self.assertIn('https://t.me/channel', urls)

    def test_mobile_and_desktop_banner_width_and_no_color(self):
        for columns in (36, 80, 120):
            output = io.StringIO()
            with patch('helpers.terminal.shutil.get_terminal_size', return_value=os.terminal_size((columns, 24))), patch.dict(os.environ, {'NO_COLOR': '1'}), contextlib.redirect_stdout(output):
                banner('SANA X MUSIC', '2.0', ready=True)
            text = output.getvalue()
            self.assertIn('S A N A', text)
            self.assertNotIn('\x1b', text)
            self.assertTrue(all(len(line) <= columns for line in text.splitlines()))

    def test_console_log_wraps_without_ansi_in_redirected_output(self):
        record = logging.LogRecord('SanaXMusic', logging.INFO, '', 1, 'SANA X MUSIC · voice engine connected and ready', (), None)
        with patch('helpers.terminal.shutil.get_terminal_size', return_value=os.terminal_size((40, 24))):
            text = ConsoleFormatter(io.StringIO()).format(record)
        self.assertNotIn('\x1b', text)
        self.assertTrue(all(len(line) <= 40 for line in text.splitlines()))
