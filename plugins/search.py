"""Expiring search choices scoped to the requesting user and chat."""
from html import escape
from helpers.style import card
from helpers.identity import is_owner
import secrets
import time
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from core.clients import bot
from helpers.api import provider, youtube
from helpers.player import PLAY_ADMIN_ONLY, is_dj
from helpers.catalog import MusicError
from plugins.play import play_request

choices = {}


async def find_songs(query, limit=5):
    """Search the catalogue, then top the list up from YouTube.

    The backup is only consulted when the catalogue comes up short, so the
    common case stays a single fast request. Picks remember their source, and
    are downloaded from exactly there later.
    """
    tracks = []
    catalogue_error = None
    try:
        tracks = await provider.search(query, limit)
    except MusicError as exc:
        catalogue_error = exc
    if len(tracks) < limit:
        backup = youtube()
        if backup is not None:
            try:
                for track in await backup.search(query, limit - len(tracks)):
                    if all(t['id'] != track['id'] for t in tracks):
                        tracks.append(track)
            except MusicError as exc:
                # Keep whatever the catalogue returned rather than failing.
                if not tracks and catalogue_error is None:
                    catalogue_error = exc
    if not tracks and catalogue_error is not None:
        raise catalogue_error
    return tracks[:limit]


@bot.on_message(filters.command('search') & filters.group)
async def search(client, message):
    if not message.from_user or len(message.command) < 2:
        return await message.reply_text('Use /search <song or artist>.')
    if not await is_dj(client, message.chat.id, message.from_user):
        return await message.reply_text(PLAY_ADMIN_ONLY)
    try:
        tracks = await find_songs(' '.join(message.command[1:]), 5)
    except MusicError as exc:
        return await message.reply_text(str(exc), parse_mode=ParseMode.DISABLED)
    if not tracks:
        return await message.reply_text('No songs found. Try adding the artist name.')
    now = time.monotonic()
    for key in list(choices):
        if choices[key]['expires'] < now:
            del choices[key]
    while len(choices) >= 100:
        choices.pop(next(iter(choices)))
    token = secrets.token_hex(6)
    choices[token] = dict(tracks=tracks, user=message.from_user.id, chat=message.chat.id, expires=now + 300)
    lines = []
    buttons = []
    for index, track in enumerate(tracks):
        badge = ' · <i>YouTube</i>' if track.get('source') == 'youtube' else ''
        lines.append(f"<b>{index+1:02d} · {escape(track['title'][:100])}</b>{badge}\n{escape(track['artist'][:80])} · {track['duration']//60}:{track['duration']%60:02d}")
        buttons.append([InlineKeyboardButton(f"{index+1}. {track['title'][:50]}", callback_data=f'music_pick:{token}:{index}')])
    await message.reply_text(card('Owner’s record collection' if is_owner(message.from_user) else 'Find your next favourite', '\n\n'.join(lines), '<i>Your selection stays open for five minutes.</i>'), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))

@bot.on_callback_query(filters.regex(r'^music_pick:([a-f0-9]{12}):([0-4])$'))
async def pick(client, query):
    _, token, index = query.data.split(':')
    choice = choices.get(token)
    if not choice or choice['expires'] < time.monotonic():
        return await query.answer('Search expired. Use /search again.', show_alert=True)
    if not query.message or choice['user'] != query.from_user.id or choice['chat'] != query.message.chat.id:
        return await query.answer('Run your own /search to choose a song.', show_alert=True)
    # The exact result the admin tapped must play — nobody else may claim it.
    if not await is_dj(client, query.message.chat.id, query.from_user):
        return await query.answer('Only group admins can start songs.', show_alert=True)
    selected = choice['tracks'][int(index)]
    choices.pop(token, None)
    await query.answer('♛ Your selection, Boss. Preparing it now…' if is_owner(query.from_user) else 'Preparing your song…')
    # 'track:<id>' is an explicit lock: resolve() fetches this exact song by id
    # and never re-runs a text search, so the chosen recording is what plays.
    await play_request(client, query.message, query='track:' + selected['id'],
                       requester=query.from_user, chosen=selected)
