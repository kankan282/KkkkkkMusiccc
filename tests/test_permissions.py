"""Only group admins start music, and a picked search result is the song that plays."""
import asyncio
import importlib.util
import sys
import types
import unittest
from collections import defaultdict
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pyrogram.enums import ChatMemberStatus as S


class PlaybackPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = types.SimpleNamespace(
            enqueue=AsyncMock(), mark_active=AsyncMock(), queues={},
            chat_locks=defaultdict(asyncio.Lock),
            request_locks=defaultdict(asyncio.Lock), request_versions=defaultdict(int))
        bot = types.SimpleNamespace(on_message=lambda *a, **k: (lambda f: f))
        self.resolve_audio = AsyncMock(
            return_value=('audio.m4a', 'Chosen Song', '3:00', '', ''))
        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MAX_QUEUE_SIZE=10, MAX_TRACK_MINUTES=30, MAX_DOWNLOAD_MB=40, OWNER_ID=1)),
            'core.clients': types.SimpleNamespace(
                bot=bot, assistant=types.SimpleNamespace(id=42), voice=types.SimpleNamespace()),
            'helpers.queue': self.state,
            'helpers.player': types.SimpleNamespace(
                controls=lambda: None, PLAY_ADMIN_ONLY='Only group admins can start songs.',
                is_dj=AsyncMock(return_value=False)),
            'helpers.api': types.SimpleNamespace(resolve_audio=self.resolve_audio),
            'helpers.media': types.SimpleNamespace(validate_audio=AsyncMock()),
            'helpers.assistant_join': types.SimpleNamespace(ensure_assistant_joined=AsyncMock()),
            'helpers.voice_chat': types.SimpleNamespace(
                bot_can_start_call=AsyncMock(return_value=(True, True)),
                lookup_assistant_member=AsyncMock(return_value=None),
                start_group_call=AsyncMock()),
            'helpers.voice_join': types.SimpleNamespace(
                describe_join_error=lambda e: None, join_voice_chat=AsyncMock()),
            'helpers.style': types.SimpleNamespace(track_card=lambda *a, **k: ''),
            'helpers.artwork': types.SimpleNamespace(
                artwork_for=AsyncMock(return_value=''), background_notice=lambda c: None),
            'database.chats': types.SimpleNamespace(save_chat=AsyncMock()),
            'database.users': types.SimpleNamespace(
                increment_play_count=AsyncMock(), save_user=AsyncMock()),
        }
        spec = importlib.util.spec_from_file_location(
            'play_perms', Path(__file__).resolve().parents[1] / 'plugins/play.py')
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, fake):
            spec.loader.exec_module(self.module)
        self.fake = fake
        self.status = types.SimpleNamespace(edit=AsyncMock())
        self.message = types.SimpleNamespace(
            chat=types.SimpleNamespace(id=-1001, title='Room'),
            from_user=types.SimpleNamespace(id=7, first_name='Member'),
            reply_to_message=None, command=['play', 'song'],
            reply_text=AsyncMock(return_value=self.status))

    async def test_non_admin_cannot_start_a_song(self):
        await self.module.play_request(None, self.message)
        self.message.reply_text.assert_awaited_once_with('Only group admins can start songs.')
        self.status.edit.assert_not_awaited()
        self.resolve_audio.assert_not_awaited()
        self.state.enqueue.assert_not_awaited()

    async def test_admin_can_start_a_song(self):
        # play.py binds is_dj at import time, so patch the module attribute.
        self.module.is_dj = AsyncMock(return_value=True)
        await self.module.play_request(None, self.message)
        self.resolve_audio.assert_awaited_once()
        # No 450-char rejection: the request reached preparation.
        for call in self.message.reply_text.await_args_list:
            self.assertNotEqual(call.args[0] if call.args else '', 'Only group admins can start songs.')

    async def test_missing_user_is_refused(self):
        self.message.from_user = None
        await self.module.play_request(None, self.message)
        self.message.reply_text.assert_awaited_once()
        self.resolve_audio.assert_not_awaited()

    async def test_picked_track_is_downloaded_by_id_not_by_title(self):
        """A /search pick must never be re-resolved by text."""
        self.module.is_dj = AsyncMock(return_value=True)
        chosen = {'id': 'abc12345', 'title': 'Dilbar Dilbar', 'duration': 200}
        await self.module.play_request(None, self.message, requester=None, chosen=chosen)
        kwargs = self.resolve_audio.await_args.kwargs
        self.assertIs(kwargs['chosen'], chosen)


class ResolveAudioLockTests(unittest.IsolatedAsyncioTestCase):
    """helpers.api.resolve_audio prefers the picked track over any text search."""

    async def test_chosen_track_bypasses_text_search(self):
        provider = types.SimpleNamespace(
            resolve=AsyncMock(return_value={'id': 'wOTPo9Mc', 'title': 'Dilbar Dilbar',
                                            'duration': 100, 'link': '', 'thumbnail': '',
                                            'quality': 320, 'source': 'jiosaavn'}),
            download=AsyncMock(return_value='f.m4a'),
            close=AsyncMock())
        provider.source_name = 'jiosaavn'
        real_api = Path(__file__).resolve().parents[1] / 'helpers/api.py'
        # Load the real helpers.catalog first, then swap only the provider
        # factory so the module under test sees the genuine MusicError class.
        import helpers.catalog as real_catalog
        fake = {
            'config': types.SimpleNamespace(Config=types.SimpleNamespace(
                MUSIC_QUALITY=320, MAX_DOWNLOAD_MB=40, MAX_TRACK_MINUTES=30,
                MUSIC_SOURCE='jiosaavn')),
            'helpers.catalog': types.SimpleNamespace(
                MusicClient=lambda **k: provider,
                MusicError=real_catalog.MusicError),
            'helpers.media': types.SimpleNamespace(
                probe_audio=AsyncMock(return_value={'duration': 100, 'bitrate': 320000,
                                                    'sample_rate': 48000, 'channels': 2})),
        }
        with patch.dict(sys.modules, fake):
            spec = importlib.util.spec_from_file_location('api_lock', real_api)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            # A pick is downloaded by id on the source it came from, never by
            # the human text that produced it.
            await module.resolve_audio('some search text',
                                      chosen={'id': 'wOTPo9Mc', 'source': 'jiosaavn'})
        provider.resolve.assert_awaited_once_with('track:wOTPo9Mc')
