"""Owner/admin self-check: why can't the assistant play here?"""
import logging

from pyrogram import filters
from pyrogram.enums import ChatMemberStatus, ParseMode
from pyrogram.types import InlineKeyboardButton as Button, InlineKeyboardMarkup as Keyboard

from config import Config
from core.clients import bot, assistant, voice
from helpers.style import card
from helpers.voice_chat import (
    NOT_A_MEMBER, UNKNOWN as UNVERIFIED, assistant_membership, bot_can_start_call,
)

# PyTgCalls AudioQuality.STUDIO is 96 kHz stereo; Telegram carries Opus at 48 kHz.
STREAM_RATE = 96000

log = logging.getLogger(__name__)

READY = '✅'
BROKEN = '❌'
QUESTION = '❓'


def _source_lines():
    """Describe exactly which music sources this deployment will use."""
    lines = []
    try:
        from helpers.api import MODE
    except Exception:
        return [f'{QUESTION} Music sources: could not be determined']

    try:
        import yt_dlp
        version = yt_dlp.version.__version__
    except Exception:
        version = None

    if MODE in ('jiosaavn',):
        return [f'{READY} Music source: the catalogue only']

    # Hosted APIs: nothing to install, and each fails differently, so they are
    # all reported separately. A count of zero is the useful signal.
    hosted = 0
    if MODE in ('youtube', 'auto', 'piped'):
        try:
            from helpers.api import piped
            provider = piped()
            if provider is not None:
                hosted = len(provider.instances)
                lines.append(f'{READY} YouTube route 1: Piped '
                             f'({hosted} API instances)')
        except Exception:
            pass
        if not hosted and MODE == 'piped':
            lines.append(f'{BROKEN} Piped is configured but no instance could be '
                         'prepared. Nothing can play.')

    if MODE in ('youtube', 'auto', 'cobalt'):
        try:
            from helpers.api import cobalt
            downloader = cobalt()
            if downloader is not None:
                lines.append(f'{READY} YouTube route 2: cobalt '
                             f'({len(downloader.instances)} API instances)')
        except Exception:
            pass

    # yt-dlp: the local extractor, used as a fallback or on its own.
    if MODE in ('youtube', 'auto', 'ytdlp'):
        if version:
            try:
                from helpers.youtube import YouTubeProvider
                runtime = YouTubeProvider.js_runtime()
            except Exception:
                runtime = None
            detail = f'yt-dlp {version}'
            if runtime:
                detail += f' · JS {runtime}'
            try:
                from helpers.youtube import _ffmpeg_available
                if not _ffmpeg_available():
                    detail += ' · no ffmpeg (raw audio)'
            except Exception:
                pass
            if getattr(Config, 'YT_COOKIES_FILE', ''):
                detail += ' · cookies'
            if getattr(Config, 'YT_PROXY', ''):
                detail += ' · proxy'
            label = 'backup (yt-dlp)' if hosted else 'YouTube (yt-dlp)'
            lines.append(f'{READY if runtime else QUESTION} Music source: {label} · {detail}')
            if not runtime and not hosted:
                lines.append('<i>No JS runtime — some videos will fail. Redeploy so the '
                             'image installs Deno.</i>')
        elif not hosted:
            lines.append(f'{BROKEN} Music source: YouTube is configured but neither Piped '
                         'nor yt-dlp is available. Nothing can play.')

    if MODE in ('auto', 'saavnapi'):
        try:
            from helpers.api import saavnapi
            hosted_catalogue = saavnapi()
            if hosted_catalogue is not None:
                lines.append(f'{READY} Fallback catalogue: saavn.dev '
                             f'({hosted_catalogue.base_url})')
        except Exception:
            pass
    if MODE == 'auto':
        lines.append(f'{READY} Last resort: the local catalogue')
    return lines or [f'{QUESTION} Music sources: none configured']


def _account(label, user_id=None, username=None):
    """Name the account so the user knows exactly whom to add."""
    bits = [f'<b>{label}</b>']
    if username:
        bits.append(f'@{username}')
    if user_id:
        bits.append(f'<code>{user_id}</code>')
    if not username and not user_id:
        bits.append('<i>(identity not loaded yet — restart the bot)</i>')
    return ' · '.join(bits)


def _admin_line(label, member, required, user_id=None, username=None):
    """Render one account's admin/fix line."""
    who = _account(label, user_id, username)
    if member is UNVERIFIED:
        # We could not check. Saying "add this account" here is what sent
        # people adding an account that was already in the group.
        return (f'{QUESTION} {who} · could not be verified.\n'
                '   ↳ The bot may lack admin rights to read members. '
                'Promote the bot, then run /voicecheck again.')
    if member is NOT_A_MEMBER:
        if username:
            hint = f'Add @{username} to the group'
        elif user_id:
            hint = f'Add account <code>{user_id}</code> to the group'
        else:
            hint = 'Restart the bot so it can report which account to add'
        return f'{BROKEN} {who} · not in this group.\n   ↳ {hint}'
    status = getattr(member, 'status', None)
    if status == ChatMemberStatus.BANNED:
        return f'{BROKEN} {who} · banned — unban this account.'
    if status == ChatMemberStatus.OWNER:
        return f'{READY} {who} · owner'
    if status == ChatMemberStatus.ADMINISTRATOR:
        privileges = getattr(member, 'privileges', None)
        can_manage = bool(privileges and getattr(privileges, 'can_manage_video_chats', False))
        can_invite = bool(privileges and getattr(privileges, 'can_invite_users', False))
        if required == 'voice' and not can_manage:
            return f'{BROKEN} {who} · admin without “Manage Video Chats”.'
        if required == 'invite' and not can_invite:
            return f'{BROKEN} {who} · admin without “Invite Users”.'
        return f'{READY} {who} · admin ({required or "all rights"} ok)'
    if status == ChatMemberStatus.RESTRICTED:
        return f'{QUESTION} {who} · restricted member — check group permissions.'
    if status == ChatMemberStatus.LEFT:
        return f'{BROKEN} {who} · left this group — /play will invite it.'
    return f'{READY} {who} · member'


@bot.on_message(filters.command('voicecheck') & filters.group)
async def voicecheck(client, message):
    chat_id = message.chat.id
    user = message.from_user
    allowed = user and user.id == Config.OWNER_ID
    if not allowed and user:
        try:
            member = await client.get_chat_member(chat_id, user.id)
            allowed = member.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)
        except Exception:
            allowed = False
    if not allowed:
        return await message.reply_text('Only group admins can run /voicecheck.')

    lines = ['<blockquote>Checking every account and right this room needs.</blockquote>']
    bot_member = None
    try:
        bot_member = await client.get_chat_member(chat_id, 'me')
    except Exception:
        pass
    lines.append(_admin_line('Bot', bot_member, 'voice',
                             user_id=getattr(client, 'id', None),
                             username=getattr(client, 'username', None)))

    assistant_member = await assistant_membership(client, assistant, chat_id)
    lines.append(_admin_line('Assistant', assistant_member, 'invite',
                             user_id=assistant.id, username=assistant.username))
    if assistant.id is None:
        lines.append('<i>Warning: assistant identity is empty — the STRING_SESSION '
                     'may be invalid. Check the startup logs.</i>')
    elif assistant_member is UNVERIFIED:
        # Say *why* it could not be verified instead of leaving people guessing.
        lines.append('<i>The bot could not read this group’s members. '
                     'Promote @%s to admin (any admin right), then run /voicecheck again.</i>'
                     % (getattr(client, 'username', None) or 'the bot'))

    can_bot_start, can_bot_manage = await bot_can_start_call(client, chat_id)
    if can_bot_manage:
        lines.append(f'{READY} Voice chat can be started by the assistant or the bot.')
    elif can_bot_start:
        lines.append(f'{QUESTION} Only the bot can start the voice chat. Give the assistant “Manage Video Chats” '
                     'so it can also unmute itself.')
    else:
        lines.append(f'{BROKEN} Neither account can start a voice chat. Promote the bot to admin with '
                     '“Manage Video Chats”, or start the voice chat manually.')

    try:
        in_call = await voice.in_call(chat_id)
    except Exception:
        in_call = False
    mark = READY if in_call else '◻️'
    lines.append(f'{mark} Assistant in the call right now: '
                 f'{"yes" if in_call else "no"}')

    try:
        engine_ready = voice.is_started and bool(getattr(voice.userbot, "is_connected", False))
    except Exception:
        engine_ready = False
    lines.append(f'{READY if engine_ready else BROKEN} Voice engine started: '
                 f'{"yes" if engine_ready else "no — restart the bot"}')

    # Audio path quality: this is what "the music sounds bad" usually means.
    lines.append(f'{READY if Config.MUSIC_QUALITY >= 320 else QUESTION} '
                 f'Download quality: {Config.MUSIC_QUALITY} kbps · '
                 f'stream: {STREAM_RATE // 1000} kHz stereo')
    # Sources: report exactly what this deployment will use, in order.
    lines.extend(_source_lines())
    lines.append(f'{READY} Who can start songs: group admins only (and the owner)')

    text = card('Voice chat check',
                '\n'.join(lines),
                '<i>Fix anything marked ❌, then send /play again.</i>')
    await message.reply_text(
        text, parse_mode=ParseMode.HTML,
        reply_markup=Keyboard([[Button('◇ Commands & guide', callback_data='sana_help')]]),
    )
