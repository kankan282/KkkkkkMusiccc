"""Bring the assistant into a group call without deadlocking the bot.

PyTgCalls only reports "connected" after it receives ``UpdateGroupCallConnection``
from Telegram. When the assistant joins a call where self-unmute is not
permitted (``join_as`` defaults to muted, and some groups mute new members), that
update never arrives and ``play()`` waits until PyTgCalls' own timeout — the bot
looks frozen and every later /play fails with the same generic error.

So the connect runs as a task. We wait for it with a deadline, and if we time out
we ask Telegram what the server thinks our join state is and unmute ourselves.
"""
import asyncio
import logging

from pyrogram import errors
from ntgcalls import TelegramServerError
from pytgcalls.exceptions import (
    NoActiveGroupCall,
    NotInCallError,
)

log = logging.getLogger(__name__)

# PyTgCalls' internal join timeout is 60s. Stay comfortably below it.
CONNECT_TIMEOUT = 45


def describe_join_error(exc):
    """Map a raw join failure to a fix the user can act on."""
    from helpers.catalog import MusicError

    if isinstance(exc, NoActiveGroupCall):
        return MusicError(
            'There was no voice chat when the assistant tried to join.\n\n'
            'Fix: start the voice chat, then send /play again.'
        )
    if isinstance(exc, errors.ChatAdminRequired):
        return MusicError(
            'The assistant is not allowed to speak here.\n\n'
            'Fix: give the assistant “Manage Video Chats” as admin, '
            'or allow members to speak in this voice chat.'
        )
    if isinstance(exc, errors.GroupcallForbidden):
        return MusicError('The voice chat has already ended. Start a new one and send /play again.')
    if isinstance(exc, errors.UserBannedInChannel):
        return MusicError('The assistant is banned from this group. Unban it, then use /play again.')
    if isinstance(exc, errors.PeerIdInvalid):
        return MusicError(
            'The assistant cannot see this group yet.\n\n'
            'Fix: send any message here from the assistant account once, then /play again.'
        )
    if isinstance(exc, errors.FloodWait):
        return MusicError(f'Telegram asked the assistant to wait {exc.value}s before joining.')
    if isinstance(exc, FileNotFoundError):
        return MusicError('The audio file was not found on disk. Try /play again.')
    if isinstance(exc, asyncio.TimeoutError):
        return MusicError(
            'The voice chat did not confirm the assistant’s join in time.\n\n'
            'Fix: start the voice chat, keep it open, then send /play again.'
        )
    return MusicError(f'The assistant could not join the voice chat ({type(exc).__name__}).')


async def _ensure_unmuted(voice, chat_id, assistant_id):
    """Undo a join that Telegram recorded as muted, so audio is publishable."""
    try:
        await voice.unmute(chat_id)
        log.info('Voice: unmuted the assistant in %s', chat_id)
        return True
    except NotInCallError:
        return None
    except Exception as exc:
        log.debug('Voice: unmute failed in %s (%s)', chat_id, type(exc).__name__)
    try:
        for participant in await voice.vcbot.get_participants(chat_id):
            if participant.user_id == assistant_id:
                if participant.muted_by_admin:
                    log.warning('Voice: assistant is muted by an admin in %s', chat_id)
                    return False
                return True
    except Exception:
        pass
    return None


async def join_voice_chat(voice, chat_id, stream, assistant_id=None):
    """Join (or re-stream into) the call. Returns a status string; raises MusicError."""
    from helpers.catalog import MusicError

    task = asyncio.create_task(voice.vcbot.play(chat_id, stream, config=voice.call_config))
    done, _ = await asyncio.wait({task}, timeout=CONNECT_TIMEOUT)

    if not done:
        # Telegram answered but never confirmed media; recover instead of hanging.
        log.warning('Voice: join handshake slow in %s; checking the server-side join state', chat_id)
        state = await _ensure_unmuted(voice, chat_id, assistant_id)
        if state:
            task.add_done_callback(_swallow)
            return 'connected'
        task.cancel()
        _swallow(task)
        if state is False:
            raise MusicError(
                'The assistant joined but an admin muted it, so nobody can hear the music.\n\n'
                'Fix: allow members to speak in this voice chat (or unmute the assistant).'
            )
        raise describe_join_error(asyncio.TimeoutError())

    error = task.exception()
    if not error:
        return 'connected'

    if isinstance(error, (NoActiveGroupCall, errors.GroupcallForbidden)):
        # Call vanished between the create and the join: retry the join once.
        log.warning('Voice: call disappeared in %s (%s); retrying join', chat_id, type(error).__name__)
        try:
            await asyncio.wait_for(voice.vcbot.play(chat_id, stream, config=voice.call_config), CONNECT_TIMEOUT)
            return 'connected'
        except Exception as retry_error:
            raise describe_join_error(retry_error) from retry_error

    if isinstance(error, TelegramServerError):
        # PyTgCalls surfaces a failed media handshake as this; unmute fixes the
        # common "joined muted, connection never confirmed" case.
        state = await _ensure_unmuted(voice, chat_id, assistant_id)
        if state:
            return 'connected'
        task = asyncio.create_task(voice.vcbot.play(chat_id, stream, config=voice.call_config))
        done, _ = await asyncio.wait({task}, timeout=CONNECT_TIMEOUT)
        if done and not task.exception():
            return 'connected'
        if done:
            error = task.exception() or error
        else:
            task.cancel()
            _swallow(task)

    raise describe_join_error(error)


def _swallow(task):
    """Keep a cancelled/finished background task from logging 'never retrieved'."""
    try:
        if not task.cancelled():
            task.exception()
    except Exception:
        pass
