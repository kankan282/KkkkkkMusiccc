"""Owner/admin self-check: why can't the assistant play here?"""
import logging

from pyrogram import filters
from pyrogram.enums import ChatMemberStatus, ParseMode
from pyrogram.types import InlineKeyboardButton as Button, InlineKeyboardMarkup as Keyboard

from config import Config
from core.clients import bot, assistant, voice
from helpers.style import card
from helpers.voice_chat import bot_can_start_call, lookup_assistant_member

log = logging.getLogger(__name__)

READY = '✅'
BROKEN = '❌'
UNKNOWN = '❓'


def _admin_line(label, member, required):
    """Render one account's admin/fix line."""
    if member is None:
        return f'{UNKNOWN} <b>{label}</b> · membership unknown — add this account to the group.'
    status = getattr(member, 'status', None)
    if status == ChatMemberStatus.BANNED:
        return f'{BROKEN} <b>{label}</b> · banned — unban this account.'
    if status == ChatMemberStatus.OWNER:
        return f'{READY} <b>{label}</b> · owner'
    if status == ChatMemberStatus.ADMINISTRATOR:
        privileges = getattr(member, 'privileges', None)
        can_manage = bool(privileges and getattr(privileges, 'can_manage_video_chats', False))
        can_invite = bool(privileges and getattr(privileges, 'can_invite_users', False))
        if required == 'voice' and not can_manage:
            return f'{BROKEN} <b>{label}</b> · admin without “Manage Video Chats”.'
        if required == 'invite' and not can_invite:
            return f'{BROKEN} <b>{label}</b> · admin without “Invite Users”.'
        return f'{READY} <b>{label}</b> · admin ({required or "all rights"} ok)'
    if status == ChatMemberStatus.RESTRICTED:
        return f'{UNKNOWN} <b>{label}</b> · restricted member — check group permissions.'
    if status == ChatMemberStatus.LEFT:
        return f'{BROKEN} <b>{label}</b> · not in this group — /play will invite it.'
    return f'{READY} <b>{label}</b> · member'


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
    lines.append(_admin_line('Bot', bot_member, 'voice'))

    assistant_member = await lookup_assistant_member(client, chat_id, assistant.id)
    lines.append(_admin_line('Assistant', assistant_member, 'invite'))

    can_bot_start, can_bot_manage = await bot_can_start_call(client, chat_id)
    if can_bot_manage:
        lines.append(f'{READY} Voice chat can be started by the assistant or the bot.')
    elif can_bot_start:
        lines.append(f'{UNKNOWN} Only the bot can start the voice chat. Give the assistant “Manage Video Chats” '
                     'so it can also unmute itself.')
    else:
        lines.append(f'{BROKEN} Neither account can start a voice chat. Promote the bot to admin with '
                     '“Manage Video Chats”, or start the voice chat manually.')

    try:
        in_call = await voice.in_call(chat_id)
    except Exception:
        in_call = False
    lines.append(f'{READY if in_call else "◻️"} Assistant in the call right now: {"yes" if in_call else "no"}')

    try:
        engine_ready = voice.is_started and bool(getattr(voice.userbot, "is_connected", False))
    except Exception:
        engine_ready = False
    lines.append(f'{READY if engine_ready else BROKEN} Voice engine started: '
                 f'{"yes" if engine_ready else "no — restart the bot"}')

    text = card('Voice chat check',
                '\n'.join(lines),
                '<i>Fix anything marked ❌, then send /play again.</i>')
    await message.reply_text(
        text, parse_mode=ParseMode.HTML,
        reply_markup=Keyboard([[Button('◇ Commands & guide', callback_data='sana_help')]]),
    )
