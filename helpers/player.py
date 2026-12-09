"""Shared playback transitions and controls."""
import asyncio
import logging
from pyrogram.enums import ChatMemberStatus, ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from config import Config
from core.clients import bot, voice
from helpers.style import track_card
from helpers.artwork import artwork_for, background_notice
from helpers.queue import queues, stop_playback, mark_active, advance_queue

log = logging.getLogger(__name__)


def controls():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Ⅱ Pause", callback_data="music_pause"), InlineKeyboardButton("▷ Resume", callback_data="music_resume"), InlineKeyboardButton("› Skip", callback_data="music_skip")],
        [InlineKeyboardButton("≡ Queue", callback_data="music_queue"), InlineKeyboardButton("□ Stop", callback_data="music_stop")],
    ])


async def is_dj(client, chat_id, user):
    """True for the configured owner and for group owner/admins."""
    if not user:
        return False
    if user.id == Config.OWNER_ID:
        return True
    try:
        member = await client.get_chat_member(chat_id, user.id)
    except Exception:
        return False
    return getattr(member, 'status', None) in (
        ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)


# Message shown whenever someone who is not an admin tries to start playback.
PLAY_ADMIN_ONLY = (
    '◇ Only group admins can start songs.\n\n'
    'Ask a group admin to use /play, or to promote you in this group.'
)


async def require_admin(client, chat_id, user):
    """Return True when ``user`` may control playback in ``chat_id``."""
    return await is_dj(client, chat_id, user)


async def announce(chat_id, track):
    artwork = track.get('artwork_path') or await artwork_for(track)
    queue = queues.get(chat_id, [])
    if not queue or queue[0]['media_stream'] is not track['media_stream']:
        return
    track['artwork_path'] = artwork
    caption = track_card(track)
    try:
        await bot.send_photo(chat_id, artwork, caption=caption, parse_mode=ParseMode.HTML, reply_markup=controls())
    except Exception:
        await bot.send_message(chat_id, caption, parse_mode=ParseMode.HTML, reply_markup=controls())


async def advance(chat_id, manual=False):
    """Caller holds the chat lock. Failed tracks are discarded, not retried forever."""
    from helpers.voice_join import describe_join_error, join_voice_chat

    track = advance_queue(chat_id, manual)
    while track:
        try:
            # The lock is held, so never wait on Telegram here: a stalled join
            # would freeze /stop, /skip and every later /play in this chat.
            await join_voice_chat(voice, chat_id, track['media_stream'])
        except Exception as exc:
            reason = describe_join_error(exc)
            log.warning("Unable to play next track in chat %s (%s): %s",
                        chat_id, type(exc).__name__, reason)
            queues[chat_id].pop(0)
            track = queues[chat_id][0] if queues[chat_id] else None
            if track is None:
                await stop_playback(chat_id)
                # 0.5s budget only: the lock must not be held for a message send.
                asyncio.create_task(_announce_end(chat_id, str(reason)))
                return
            continue
        await mark_active(chat_id, track['stream_type'])
        background_notice(announce(chat_id, track))
        return
    await stop_playback(chat_id)
    asyncio.create_task(_announce_end(chat_id, "Queue finished. Left the voice chat."))


async def _announce_end(chat_id, text):
    try:
        await bot.send_message(chat_id, text)
    except Exception:
        log.warning("Could not announce the end of the queue in %s", chat_id)


def queue_text(chat_id):
    """The queue as plain lines, used where a card is not appropriate."""
    queue = queues.get(chat_id, [])
    if not queue:
        return "The queue is empty. Use /play followed by a song name."
    lines = [f"Now playing: {queue[0]['title']} ({queue[0]['duration']})"]
    lines += [f"{i}. {t['title'][:100]} ({t['duration']})"
              for i, t in enumerate(queue[1:21], 1)]
    lines.append(f"\n{len(queue)-1} tracks waiting. "
                 "Use /remove <position> or /move <from> <to>.")
    return "\n".join(lines)


def now_playing(chat_id):
    """Rich detail for the current track, for the /now card.

    The card used to be one line of text. It now reports the same facts a
    listener actually asks about: how long the track is, who requested it, and
    how much is left in the queue.
    """
    queue = queues.get(chat_id, [])
    if not queue:
        return None, "Nothing is playing right now. Use /play to set the mood."
    track = queue[0]
    waiting = max(len(queue) - 1, 0)
    detail = [f"<b>{track['title'][:150]}</b>"]
    bits = [str(track.get('duration') or '--:--')]
    if track.get('requested_by'):
        bits.append(f"requested by {track['requested_by'][:60]}")
    detail.append(' · '.join(bits))
    detail.append(f"{waiting} track{'s' if waiting != 1 else ''} waiting"
                  if waiting else 'Nothing queued after this')
    return track, '\n'.join(detail)
