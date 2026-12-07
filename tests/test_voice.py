"""The assistant must be able to *start* and *join* a call, and say why when it can't."""
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from pyrogram import errors
from pyrogram.enums import ChatMemberStatus as S

from helpers import voice_chat, voice_join
from helpers.catalog import MusicError


def admin(manage_voice=True, invite=True):
    return NS(status=S.ADMINISTRATOR,
              privileges=NS(can_manage_video_chats=manage_voice, can_invite_users=invite))


class BotRightsTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_can_always_start(self):
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status=S.OWNER)))
        self.assertEqual(await voice_chat.bot_can_start_call(bot, -1001), (True, True))

    async def test_admin_with_manage_voice_chats(self):
        bot = NS(get_chat_member=AsyncMock(return_value=admin(manage_voice=True)))
        self.assertEqual(await voice_chat.bot_can_start_call(bot, -1001), (True, True))

    async def test_admin_without_manage_voice_chats(self):
        bot = NS(get_chat_member=AsyncMock(return_value=admin(manage_voice=False)))
        self.assertEqual(await voice_chat.bot_can_start_call(bot, -1001), (True, False))

    async def test_plain_member_cannot_start(self):
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status=S.MEMBER)))
        self.assertEqual(await voice_chat.bot_can_start_call(bot, -1001), (False, False))


class AssistantLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_participant_returns_none(self):
        bot = NS(get_chat_member=AsyncMock(side_effect=errors.UserNotParticipant()))
        self.assertIsNone(await voice_chat.lookup_assistant_member(bot, -1001, 42))

    async def test_missing_admin_rights_does_not_crash_the_play(self):
        # Previously this exception escaped as the generic "Unable to start" text.
        bot = NS(get_chat_member=AsyncMock(side_effect=errors.ChatAdminRequired()))
        self.assertIsNone(await voice_chat.lookup_assistant_member(bot, -1001, 42))


class StartCallTests(unittest.IsolatedAsyncioTestCase):
    def client(self, error=None):
        return NS(resolve_peer=AsyncMock(return_value='peer'),
                  invoke=AsyncMock(side_effect=error))

    async def test_assistant_starts_the_call_first(self):
        assistant, bot = self.client(), self.client()
        who = await voice_chat.start_group_call(bot, assistant, -1001, True, True)
        self.assertEqual(who, 'assistant')
        assistant.invoke.assert_awaited_once()
        bot.invoke.assert_not_awaited()

    async def test_bot_starts_when_assistant_lacks_rights(self):
        assistant = self.client(error=errors.ChatAdminRequired())
        bot = self.client()
        who = await voice_chat.start_group_call(bot, assistant, -1001, True, True)
        self.assertEqual(who, 'bot')
        bot.invoke.assert_awaited_once()

    async def test_no_account_can_start_reports_the_fix(self):
        assistant = self.client(error=errors.ChatAdminRequired())
        bot = self.client(error=errors.ChatAdminRequired())
        with self.assertRaises(MusicError) as caught:
            await voice_chat.start_group_call(bot, assistant, -1001, True, True)
        self.assertIn('Manage Video Chats', str(caught.exception))

    async def test_missing_rights_for_both_names_the_real_cause(self):
        with self.assertRaises(MusicError) as caught:
            await voice_chat.start_group_call(self.client(), self.client(), -1001, False, False)
        self.assertIn('Manage Video Chats', str(caught.exception))

    async def test_already_started_is_reported_not_swallowed(self):
        assistant = self.client(error=errors.GroupcallAlreadyStarted())
        with self.assertRaises(MusicError) as caught:
            await voice_chat.start_group_call(self.client(), assistant, -1001, True, True)
        self.assertIn('already', str(caught.exception).lower())

    async def test_flood_wait_surfaces_the_wait(self):
        assistant = self.client(error=errors.FloodWait(value=17))
        with self.assertRaises(MusicError) as caught:
            await voice_chat.start_group_call(self.client(), assistant, -1001, True, True)
        self.assertIn('17', str(caught.exception))


class Voice:
    """Fake VoiceClient with PyTgCalls-shaped surface."""
    def __init__(self, join=None, unmute_ok=True, participants=()):
        self.call_config = object()
        self.unmute = AsyncMock(side_effect=None if unmute_ok else RuntimeError('no'))
        self.vcbot = NS(play=AsyncMock(side_effect=join),
                        get_participants=AsyncMock(return_value=list(participants)))


class JoinTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_join(self):
        voice = Voice()
        self.assertEqual(await voice_join.join_voice_chat(voice, -1001, 'stream', 42), 'connected')

    async def test_no_active_call_is_retried_once(self):
        calls = {'n': 0}

        async def play(*args, **kwargs):
            calls['n'] += 1
            if calls['n'] == 1:
                raise voice_join.NoActiveGroupCall()

        voice = Voice(join=play)
        self.assertEqual(await voice_join.join_voice_chat(voice, -1001, 'stream', 42), 'connected')
        self.assertEqual(calls['n'], 2)

    async def test_missing_voice_chat_tells_the_user_to_start_one(self):
        voice = Voice(join=voice_join.NoActiveGroupCall())
        with self.assertRaises(MusicError) as caught:
            await voice_join.join_voice_chat(voice, -1001, 'stream', 42)
        self.assertIn('start the voice chat', str(caught.exception).lower())

    async def test_assistant_without_rights_names_the_right_to_grant(self):
        voice = Voice(join=errors.ChatAdminRequired())
        with self.assertRaises(MusicError) as caught:
            await voice_join.join_voice_chat(voice, -1001, 'stream', 42)
        self.assertIn('Manage Video Chats', str(caught.exception))

    async def test_slow_handshake_unmutes_instead_of_hanging(self):
        # Telegram accepted the join but never sent UpdateGroupCallConnection.
        started = asyncio.Event()

        async def play(*args, **kwargs):
            started.set()
            await asyncio.sleep(3600)

        voice = Voice(join=play)
        with patch.object(voice_join, 'CONNECT_TIMEOUT', 0.05):
            self.assertEqual(await voice_join.join_voice_chat(voice, -1001, 'stream', 42), 'connected')
        self.assertTrue(started.is_set())
        voice.unmute.assert_awaited_once_with(-1001)

    async def test_muted_by_admin_is_reported_clearly(self):
        async def play(*args, **kwargs):
            await asyncio.sleep(3600)

        voice = Voice(join=play, unmute_ok=False,
                      participants=[NS(user_id=42, muted_by_admin=True)])
        with patch.object(voice_join, 'CONNECT_TIMEOUT', 0.05):
            with self.assertRaises(MusicError) as caught:
                await voice_join.join_voice_chat(voice, -1001, 'stream', 42)
        self.assertIn('muted', str(caught.exception).lower())

    async def test_banned_assistant_is_explained(self):
        voice = Voice(join=errors.UserBannedInChannel())
        with self.assertRaises(MusicError) as caught:
            await voice_join.join_voice_chat(voice, -1001, 'stream', 42)
        self.assertIn('banned', str(caught.exception))

    async def test_unknown_error_never_leaks_the_generic_text(self):
        voice = Voice(join=ValueError('boom'))
        with self.assertRaises(MusicError) as caught:
            await voice_join.join_voice_chat(voice, -1001, 'stream', 42)
        self.assertIn('ValueError', str(caught.exception))
        self.assertNotIn('Unable to start this song', str(caught.exception))


class VoicecheckNamingTests(unittest.TestCase):
    """The check must name the exact account to add, never a bare 'unknown'."""

    @classmethod
    def setUpClass(cls):
        import importlib.util, sys, types
        from pathlib import Path
        from unittest.mock import patch

        stub = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(OWNER_ID=1)),
            'core.clients': types.SimpleNamespace(
                bot=types.SimpleNamespace(on_message=lambda *a, **k: (lambda f: f)),
                assistant=types.SimpleNamespace(id=8152345678, username='sana_assistant'),
                voice=types.SimpleNamespace()),
            'helpers.style': types.SimpleNamespace(card=lambda t, b, n='': f'{t}\n{b}\n{n}'),
        }
        spec = importlib.util.spec_from_file_location('voicecheck_under_test', Path('plugins/voicecheck.py'))
        cls.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, stub):
            spec.loader.exec_module(cls.module)

    def test_missing_assistant_shows_username_and_id(self):
        line = self.module._admin_line('Assistant', None, 'invite',
                                       user_id=8152345678, username='sana_assistant')
        self.assertIn('@sana_assistant', line)
        self.assertIn('8152345678', line)
        self.assertIn('Add @sana_assistant', line)
        self.assertNotIn('None', line)

    def test_missing_assistant_without_username_uses_the_numeric_id(self):
        line = self.module._admin_line('Assistant', None, 'invite',
                                       user_id=8152345678, username=None)
        self.assertIn('8152345678', line)
        self.assertNotIn('None', line)

    def test_fully_unknown_identity_asks_for_a_restart(self):
        line = self.module._admin_line('Assistant', None, 'invite')
        self.assertIn('Restart the bot', line)
        self.assertNotIn('None', line)

    def test_present_member_lists_identity_and_status(self):
        line = self.module._admin_line('Assistant', NS(status=S.MEMBER), 'invite',
                                       user_id=8152345678, username='sana_assistant')
        self.assertIn('@sana_assistant', line)
        self.assertIn('member', line)
