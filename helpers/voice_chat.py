"""Start and join a group voice chat, reporting a precise failure reason.

Two accounts matter here:

* **assistant** — the user (MTProto) account that streams audio into the call.
  Telegram only lets user accounts join a group call.
* **bot** — the command bot. It cannot join a call, but it *can* start one when
  it is an admin that holds "Manage Video Chats" (``can_manage_video_chats``).

The previous flow only ever asked the assistant to create the call, so every
missing privilege collapsed into one vague "Unable to start this song" reply.
Each step below maps a specific Telegram refusal to a specific fix.
"""
import asyncio
import logging
import random

from pyrogram import errors
from pyrogram.enums import ChatMemberStatus
from pyrogram.raw.functions.phone import CreateGroupCall

from helpers.catalog import MusicError

log = logging.getLogger(__name__)

# Telegram rate-limits call creation. Never block a queue for a minute; a long
# wait is reported to the requester instead.
FLOOD_WAIT_LIMIT = 30


async def lookup_assistant_member(bot, chat_id, assistant_id):
    """Return the assistant's membership status, or ``None`` when unknowable."""
    try:
        return await bot.get_chat_member(chat_id, assistant_id)
    except errors.UserNotParticipant:
        return None
    except (errors.ChatAdminRequired, errors.ChatWriteForbidden):
        log.info('Voice check: cannot inspect members of %s (bot is not admin)', chat_id)
        return None
    except errors.RPCError as exc:
        log.info('Voice check: member lookup failed in %s (%s)', chat_id, type(exc).__name__)
        return None


async def bot_can_start_call(bot, chat_id):
    """Return ``(can_start, has_manage_voice_chats)`` for the command bot."""
    try:
        member = await bot.get_chat_member(chat_id, 'me')
    except errors.RPCError:
        return True, True  # Unknown: let Telegram arbitrate.
    status = getattr(member, 'status', None)
    if status == ChatMemberStatus.OWNER:
        return True, True
    if status == ChatMemberStatus.ADMINISTRATOR:
        privileges = getattr(member, 'privileges', None)
        return True, bool(privileges and getattr(privileges, 'can_manage_video_chats', False))
    return False, False


def _start_error(exc, who):
    """Translate a raw CreateGroupCall refusal into an actionable message."""
    if isinstance(exc, errors.GroupcallAlreadyStarted):
        return MusicError('A voice chat is already running here. Join it and try /play again.')
    if isinstance(exc, errors.FloodWait):
        return MusicError(f'Telegram asked us to wait {exc.value}s before starting the voice chat.')
    if isinstance(exc, errors.ChatAdminRequired):
        if who == 'assistant':
            return MusicError(
                'The assistant account may not start a voice chat here.\n\n'
                'Fix: give the assistant “Manage Video Chats” as admin, '
                'or start the voice chat yourself and send /play again.'
            )
        return MusicError(
            'The bot may not start a voice chat here.\n\n'
            'Fix: promote the bot to admin with “Manage Video Chats”.'
        )
    if isinstance(exc, errors.ChatWriteForbidden):
        return MusicError('The bot cannot post in this group, so it cannot manage the voice chat.')
    if isinstance(exc, errors.PeerIdInvalid):
        return MusicError('Telegram does not recognise this group yet. Send /play once more.')
    if isinstance(exc, asyncio.TimeoutError):
        return MusicError('Telegram did not answer while starting the voice chat. Try /play again.')
    return MusicError(f'Telegram refused to start the voice chat ({type(exc).__name__}).')


async def _create_call_with(client, chat_id):
    """Create a group call as ``client``. Raises the raw Telegram error."""
    peer = await asyncio.wait_for(client.resolve_peer(chat_id), timeout=20)
    return await asyncio.wait_for(
        client.invoke(CreateGroupCall(peer=peer, random_id=random.randint(1, 2**31 - 1))),
        timeout=25,
    )


async def start_group_call(bot, assistant, chat_id, can_bot_start, can_bot_manage):
    """Create the voice chat, preferring the assistant and falling back to the bot.

    The assistant should be the creator so it can freely unmute itself; the bot
    only takes over when the assistant lacks "Manage Video Chats".
    """
    if can_bot_manage:
        try:
            await _create_call_with(assistant, chat_id)
            log.info('Voice chat started by the assistant in %s', chat_id)
            return 'assistant'
        except (errors.GroupcallAlreadyStarted, errors.FloodWait) as exc:
            raise _start_error(exc, 'assistant') from exc
        except errors.RPCError as exc:
            assistant_error = exc
            log.warning('Assistant could not create the call in %s (%s); trying the bot',
                        chat_id, type(exc).__name__)
    else:
        assistant_error = None

    if can_bot_start:
        try:
            await _create_call_with(bot, chat_id)
            log.info('Voice chat started by the bot in %s', chat_id)
            return 'bot'
        except errors.FloodWait as exc:
            raise _start_error(exc, 'bot') from exc
        except errors.RPCError as exc:
            if isinstance(exc, errors.GroupcallAlreadyStarted):
                return 'existing'
            raise _start_error(exc, 'bot') from exc

    if assistant_error is not None:
        raise _start_error(assistant_error, 'assistant')
    raise MusicError(
        'Nobody here can start a voice chat yet.\n\n'
        'Fix: give the bot “Manage Video Chats”, start the voice chat yourself, '
        'then send /play again.'
    )
