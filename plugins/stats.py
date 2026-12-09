from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from config import Config
from core.clients import bot
from database.users import get_user_ids
from database.chats import get_chat_ids
from helpers.queue import active_audio_chats, active_video_chats
from helpers.utils import uptime
from helpers.style import card
from helpers.notifications import send_with_art, edit_with_art
from helpers.access import private_owner

async def stats_screen():
    try:
        groups_count = str(len(await get_chat_ids()))
        listeners_count = str(len(await get_user_ids()))
    except Exception:
        groups_count = 'unavailable (check MONGO_URL)'
        listeners_count = 'unavailable (check MONGO_URL)'
    text = card('Owner’s observatory',
                f'<blockquote>Uptime · {uptime()}\nAudio rooms · {len(active_audio_chats)}\nVideo rooms · {len(active_video_chats)}</blockquote>\n'
                f'<b>Groups</b> · {groups_count}\n<b>Listeners</b> · {listeners_count}',
                f'<i>♛ {Config.OWNER_NAME} ({Config.OWNER_USERNAME}) · 𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂 Owner Desk</i>')
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton('↻ Refresh', callback_data='sana_stats'), InlineKeyboardButton('‹ Guide', callback_data='sana_help')],
    ])
    return text, keyboard

@bot.on_message(filters.command('stats') & filters.user(Config.OWNER_ID) & filters.private)
async def stats_command(client, message):
    text, keyboard = await stats_screen()
    await send_with_art(client, message.chat.id, text, keyboard,
                        image='assets/sana-owner.png')

@bot.on_callback_query(filters.regex('^sana_stats$'))
async def stats_refresh(client, query):
    if not query.message or not private_owner(query.from_user, query.message.chat, Config.OWNER_ID):
        return await query.answer('This page is unavailable.', show_alert=True)
    await query.answer()
    text, keyboard = await stats_screen()
    await edit_with_art(client, query.message, text, keyboard,
                        image='assets/sana-owner.png')
