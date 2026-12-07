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


# ``lookup_assistant_member`` used to return None for two very different
# situations: "definitely not a member" and "could not find out". /voicecheck
# then told people to add an account that was already in the group. These
# sentinels keep the two apart.
NOT_A_MEMBER = 'not_a_member'
UNKNOWN = 'unknown'


async def lookup_assistant_member(bot, chat_id, assistant_id):
    """Return the member object, ``NOT_A_MEMBER``, or ``UNKNOWN`` (couldn't check).

    Never guess: a lookup we could not perform must not be reported as
    "not in this group", because that sends people chasing a ghost.
    """
    try:
        return await bot.get_chat_member(chat_id, assistant_id)
    except errors.UserNotParticipant:
        # Authoritative: Telegram says this account is not in the chat.
        return NOT_A_MEMBER
    except (errors.ChatAdminRequired, errors.ChatWriteForbidden):
        log.warning('Voice check: bot lacks admin rights to inspect members of %s', chat_id)
        return UNKNOWN
    except errors.PeerIdInvalid:
        # The assistant id is unknown to the bot's peer cache. It may still be
        # a member; only a real check can tell.
        log.warning('Voice check: assistant peer unknown in %s', chat_id)
        return UNKNOWN
    except errors.RPCError as exc:
        log.warning('Voice check: member lookup failed in %s (%s)', chat_id, type(exc).__name__)
        return UNKNOWN


async def assistant_membership(bot, assistant, chat_id):
    """Resolve the assistant's membership, retrying through the assistant client.

    The bot sometimes cannot see a user account (privacy, missing peer cache),
    yet the account itself can always confirm its own chats. Query the userbot
    as a fallback before ever claiming the account is absent.
    """
    member = await lookup_assistant_member(bot, chat_id, getattr(assistant, 'id', None))
    if not isinstance(member, str):
        return member
    if member is NOT_A_MEMBER:
        # Double-check from the assistant's own session: a bot-side
        # USER_NOT_PARTICIPANT can be wrong when the peer cache is stale.
        confirmed = await _assistant_sees_chat(assistant, chat_id)
        if confirmed is None:
            return NOT_A_MEMBER
        if confirmed:
            log.info('Voice check: bot said absent but the assistant is in %s', chat_id)
            return _synthetic_member()
        return NOT_A_MEMBER
    # UNKNOWN from the bot: the assistant can still answer for itself.
    confirmed = await _assistant_sees_chat(assistant, chat_id)
    if confirmed is None:
        return UNKNOWN
    return _synthetic_member() if confirmed else NOT_A_MEMBER


async def _assistant_sees_chat(assistant, chat_id):
    """True/False when the assistant can tell, ``None`` when it cannot."""
    get_chat = getattr(assistant, 'get_chat', None)
    if not callable(get_chat):
        return None
    try:
        await get_chat(chat_id)
        return True
    except (errors.ChannelPrivate, errors.UserNotParticipant):
        return False
    except Exception:
        return None


def _synthetic_member():
    """Present the confirmed membership as a normal member object."""
    from pyrogram.enums import ChatMemberStatus
    from pyrogram.types import ChatMember

    class _Confirmed:
        status = ChatMemberStatus.MEMBER
        privileges = None

    return _Confirmed()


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
