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
    """Describe exactly where this deployment's audio comes from.

    Two independent things have to be true for a song to play, and they fail
    for different reasons, so they are reported separately:

    * ``yt-dlp`` finds the song (flat YouTube search, metadata only)
    * the downloader API turns the chosen video into an MP3
    """
    lines = []

    try:
        import yt_dlp
        version = yt_dlp.version.__version__
    except Exception:
        version = None

    if version:
        runtime = None
        try:
            from helpers import nexray
            # Report the JS runtime the search path would get; it lives in
            # yt-dlp, so ask yt-dlp directly instead of importing a provider.
            from yt_dlp.globals import supported_js_runtimes
            for _, runtime_cls in supported_js_runtimes.value.items():
                info = getattr(runtime_cls(path=None), 'info', None)
                if info is not None and getattr(info, 'supported', False):
                    runtime = f'{info.name} {info.version}'
                    break
        except Exception:
            pass
        detail = f'yt-dlp {version}'
        if runtime:
            detail += f' · JS {runtime}'
        lines.append(f'{READY} Song search: {detail}')
        if not runtime:
            lines.append('<i>No JavaScript runtime — some searches return '
                         'nothing. Redeploy so the image installs Deno.</i>')
    else:
        lines.append(f'{BROKEN} Song search: yt-dlp is missing. Names will not '
                     'resolve — paste a YouTube link instead.')

    # The downloader API. Its base URL is deliberately not printed: it is
    # configuration, and a diagnostic card is not the place for it.
    try:
        from helpers.api import provider as music_provider, is_configured
        client = music_provider()
        if client is None:
            lines.append(f'{BROKEN} Audio download: the music downloader failed '
                         'to start. Check the startup logs.')
        elif not is_configured():
            lines.append(f'{BROKEN} Audio download: no downloader API is '
                         'configured. Set DOWNLOADER_API_URL in the deployment '
                         'variables, then redeploy.')
        else:
            last = getattr(client, '_last_error', '') or ''
            if last:
                lines.append(f'{QUESTION} Audio download: configured, last '
                             f'error was — {last}')
            else:
                lines.append(f'{READY} Audio download: downloader API configured')
    except Exception:
        lines.append(f'{QUESTION} Audio download: could not be determined')

    # ffmpeg/ffprobe are what verify a file really is playable audio before it
    # reaches the voice chat.
    import shutil
    missing = [tool for tool in ('ffmpeg', 'ffprobe') if not shutil.which(tool)]
    if missing:
        lines.append(f'{QUESTION} Audio check: {" and ".join(missing)} not found '
                     'on PATH — quality cannot be verified.')
    else:
        lines.append(f'{READY} Audio check: ffmpeg and ffprobe available')

    lines.append(f'{READY} Requested quality: {Config.MUSIC_QUALITY} kbps')
    return lines


def _account(label, user_id=None, username=None):
    """Name the account so the user knows exactly whom to add.

    A caller that passes neither identifier gets just the label: the playback
    account is deliberately not named in group output, and printing
    "identity not loaded" for it would be a lie.
    """
    bits = [f'<b>{label}</b>']
    if username:
        bits.append(f'@{username}')
    if user_id:
        bits.append(f'<code>{user_id}</code>')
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
            hint = ('The account configured for playback has not joined this '
                    'group yet — make the bot admin with “Invite Users” so it '
                    'can add it automatically.')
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
    # The playback account is named only when it is missing, because that is
    # the one case where the owner has to act. Its @username and ID stay out
    # of group output on purpose: they identify a login, not a feature.
    if assistant.id is None:
        lines.append(f'{BROKEN} Playback account: not loaded')
    else:
        lines.append(_admin_line('Playback account', assistant_member, 'invite'))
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
    from helpers.notifications import send_with_art
    await send_with_art(
        message._client, message.chat.id, text,
        Keyboard([[Button('◇ Commands & guide', callback_data='sana_help')]]),
        image='assets/sana-voicecheck.png',
    )
