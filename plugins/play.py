"""Prepare requests without holding the voice-control lock."""
import asyncio
import logging
from pathlib import Path
from pyrogram import filters
from pyrogram.enums import ChatMemberStatus, ParseMode
from pytgcalls.types import MediaStream, AudioQuality
from config import Config
from core.clients import bot, assistant, voice
from database.chats import save_chat
from database.users import increment_play_count, save_user
from helpers.api import resolve_audio
from helpers.errors import MusicError
from helpers.media import validate_audio
from helpers.assistant_join import ensure_assistant_joined
from helpers.player import PLAY_ADMIN_ONLY, controls, is_dj
from helpers.style import track_card
from helpers.identity import is_owner, selection_name
from helpers.artwork import artwork_for, background_notice
from helpers.queue import enqueue, mark_active, queues, chat_locks, request_locks, request_versions
from helpers.voice_chat import bot_can_start_call, lookup_assistant_member, start_group_call
from helpers.voice_join import describe_join_error, join_voice_chat

log = logging.getLogger(__name__)

@bot.on_message(filters.command('play') & filters.group)
async def play_command(client, message):
    await play_request(client, message)

async def play_request(client, message, query=None, requester=None, chosen=None):
    chat_id = message.chat.id
    version = request_versions[chat_id]
    # Every entry point (command, search pick, queue reorder) passes through
    # here, so the admin gate lives here rather than in each handler.
    user = requester or message.from_user
    if not await can_start_playback(client, chat_id, user):
        return await message.reply_text(PLAY_ADMIN_ONLY)
    # Preserve request order without delaying pause, skip, stop or stream-end events.
    async with request_locks[chat_id]:
        if version != request_versions[chat_id]:
            return
        await prepare_request(client, message, query, requester, version, chosen)


async def can_start_playback(client, chat_id, user):
    """Group admins (and the configured owner) start songs; nobody else."""
    if not user:
        return False
    return await is_dj(client, chat_id, user)

async def prepare_request(client, message, query, requester, version, chosen=None):
    chat_id = message.chat.id
    user = requester or message.from_user
    if not user:
        return await message.reply_text('Send /play from your personal account.')
    if len(queues.get(chat_id, [])) >= Config.MAX_QUEUE_SIZE:
        return await message.reply_text('The queue is full. Remove a song or wait for a free place.')
    reply = message.reply_to_message if query is None else None
    attachment = (reply.audio or reply.voice) if reply else None
    if not attachment and query is None and len(message.command) < 2:
        return await message.reply_text(
            '◇ Set the mood\n\n'
            '/play song name\n'
            '/play https://youtu.be/…\n'
            '/play <an MP3 link from this bot>\n'
            'Or reply to an audio file with /play.')
    status = await message.reply_text('♛ Welcome, Boss. Preparing your selection…' if is_owner(user) else '◇ Finding your sound…')
    try:
        if attachment:
            if (attachment.file_size or 0) > Config.MAX_DOWNLOAD_MB * 1024 * 1024 or (attachment.duration or 0) > Config.MAX_TRACK_MINUTES * 60:
                raise MusicError('Choose a smaller or shorter audio file.')
            directory = Path('downloads')
            directory.mkdir(exist_ok=True)
            path = directory / f'telegram_{attachment.file_unique_id}.audio'
            # Per-message unique partial names and atomic publication avoid incomplete cache hits.
            if not path.exists():
                temporary = path.with_suffix(f'.{chat_id}.{message.id}.part')
                try:
                    downloaded = await reply.download(file_name=str(temporary.resolve()))
                    if not downloaded or not temporary.exists():
                        raise MusicError('Audio download did not complete. Please try again.')
                    if temporary.stat().st_size > Config.MAX_DOWNLOAD_MB * 1024 * 1024:
                        raise MusicError('This audio exceeds the download size limit.')
                    await validate_audio(temporary, Config.MAX_TRACK_MINUTES * 60)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
            try:
                await validate_audio(path, Config.MAX_TRACK_MINUTES * 60)
            except MusicError:
                path.unlink(missing_ok=True)
                raise
            title = getattr(attachment, 'title', None) or getattr(attachment, 'file_name', None) or 'Your audio'
            seconds = attachment.duration or 0
            duration = f'{seconds // 60}:{seconds % 60:02d}'
            link, thumbnail = '', 'assets/lounge.jpg'
        else:
            path, title, duration, link, thumbnail = await resolve_audio(
                query or _request_text(message), chosen=chosen)
        stream = MediaStream(str(path), video_flags=MediaStream.Flags.IGNORE,
                             audio_parameters=AudioQuality.STUDIO)
        async with chat_locks[chat_id]:
            if version != request_versions[chat_id]:
                return await status.edit('◇ Request cancelled. The session was stopped.')
            if len(queues.get(chat_id, [])) >= Config.MAX_QUEUE_SIZE:
                return await status.edit('The queue is full.')
            if not queues.get(chat_id):
                reason = await start_playback(message.chat, stream)
                if reason:
                    return await status.edit(reason, parse_mode=ParseMode.DISABLED)
                await status.edit('♛ Connecting the assistant to the voice chat…')
            requested_by = selection_name(user)
            position = await enqueue(chat_id, stream, title, duration, link, thumbnail, 'Audio', message.chat.title, '', requested_by)
            track = queues[chat_id][-1]
            track['is_owner'] = is_owner(user)
            if track['is_owner']:
                log.info('Owner selection · %s', 'Playing' if position == 0 else 'Queued')
            thumbs = getattr(attachment, 'thumbs', None) if attachment else None
            if thumbs:
                track['telegram_thumbnail'] = thumbs[-1].file_id
            if position == 0:
                await mark_active(chat_id, 'Audio')
    except MusicError as exc:
        return await status.edit(str(exc), parse_mode=ParseMode.DISABLED)
    except Exception as exc:
        log.exception('Could not prepare or start audio in chat %s (%s)', chat_id, type(exc).__name__)
        return await status.edit(
            f'Something broke while preparing this track ({type(exc).__name__}). '
            'Nothing is left running — send /play again, or /start if it repeats.',
            parse_mode=ParseMode.DISABLED)

    # The next request and voice controls do not wait for cover downloads/rendering.
    background_notice(play_notice(client, message, status, track))
    try:
        await save_user(user.id, user.first_name)
        await increment_play_count(user.id)
        await save_chat(chat_id)
    except Exception:
        log.warning('Playback started; statistics could not be saved')


def _request_text(message):
    """The text of a /play request, with a pasted link kept intact.

    Pyrogram splits "song name https://youtu.be/x" into command tokens the
    same way the shell would, so plain ' '.join() is fine for a name. A link
    is different: Telegram also appends "+" from forwarded text and the URL
    may arrive percent-encoded, and join() would silently cut it at a space.
    Reading the raw message text instead keeps the link whole.
    """
    raw = (getattr(message, 'text', None) or '').strip()
    command = getattr(message, 'command', None) or []
    if not raw:
        return ' '.join(command[1:])
    # Drop the command word itself, then the bot mention if present.
    parts = raw.split(None, 1)
    rest = parts[1] if len(parts) > 1 else ''
    tokens = rest.split()
    while tokens and tokens[0].startswith('/'):
        tokens.pop(0)
    return ' '.join(tokens).strip()


def _assistant_label():
    """Describe the playback account without exposing it in chat.

    Naming the account in a group told every member which login to pester, and
    the owner asked for it to be removed. Operators who need the identity have
    it in the startup logs and in /voicecheck's private output.
    """
    username = getattr(assistant, 'username', None)
    user_id = getattr(assistant, 'id', None)
    if username or user_id:
        return 'the player account configured for this deployment'
    return 'the player account, which is not loaded yet — check the startup logs'


async def start_playback(chat, stream):
    """Get the assistant into the call. Returns an error message, or None on success.

    Order matters: a *user account* must own the call before it joins, so the
    assistant tries first and the bot only takes over when the assistant lacks
    "Manage Video Chats". Every refusal is attributed to the account that hit it.
    """
    chat_id = chat.id
    can_bot_start, can_bot_manage = await bot_can_start_call(bot, chat_id)
    # lookup_assistant_member returns a member object, NOT_A_MEMBER or
    # UNKNOWN. Only a real object may be inspected; the sentinels are strings
    # and must fall through to the join attempt, which reports what happened.
    member = await lookup_assistant_member(bot, chat_id, assistant.id)
    if not isinstance(member, str) and member is not None:
        if member.status == ChatMemberStatus.BANNED:
            return 'The assistant is banned from this group. Unban it, then use /play again.'
    elif member is None:
        log.info('Voice: assistant membership in %s is unknowable; attempting join', chat_id)

    try:
        await ensure_assistant_joined(bot, assistant, chat)
    except MusicError as exc:
        log.info('Voice: playback account could not join (%s)', exc)
        return str(exc)

    already_joined = await voice.in_call(chat_id)
    if not already_joined:
        try:
            await start_group_call(bot, assistant, chat_id, can_bot_start, can_bot_manage)
        except MusicError as exc:
            return str(exc)

    try:
        await join_voice_chat(voice, chat_id, stream, assistant_id=assistant.id)
    except MusicError as exc:
        return str(exc)
    except Exception as exc:
        log.exception('Voice: unexpected join failure in %s', chat_id)
        return describe_join_error(exc) or (
            'The voice engine refused to join this chat '
            f'({type(exc).__name__}). Check the voice chat is open, then send /play again.')
    return None


async def play_notice(client, message, status, track):
    temporary = None
    try:
        if track.get('telegram_thumbnail'):
            import uuid
            temporary = Path('downloads') / f'cover_{uuid.uuid4().hex}.jpg'
            try:
                await asyncio.wait_for(client.download_media(track['telegram_thumbnail'], file_name=str(temporary.resolve())), 5)
                if temporary.exists():
                    track['thumbnail'] = str(temporary.resolve())
            except Exception:
                pass
        artwork = await artwork_for(track)
        track['artwork_path'] = artwork
        queue = queues.get(message.chat.id, [])
        position = next((i for i, item in enumerate(queue) if item['media_stream'] is track['media_stream']), None)
        # An old preparation notice must not claim that a stopped/skipped song is playing.
        if position is None:
            try:
                await status.delete()
            except Exception:
                pass
            return
        caption = track_card(track, position)
        try:
            await message.reply_photo(artwork, caption=caption, parse_mode=ParseMode.HTML, reply_markup=controls())
            await status.delete()
        except Exception:
            await status.edit(caption, parse_mode=ParseMode.HTML, reply_markup=controls())
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
