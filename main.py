"""SANA X MUSIC · Telegram Voice Chat Music Bot."""
import asyncio
import logging
import os
import shutil
from pathlib import Path
from pyrogram import idle
from config import Config
from core.clients import bot, assistant, voice
from core.decorators import register_voice_handlers
from database.client import ping_database
from helpers.api import close_catalog
from helpers.terminal import banner, configure_logging
from helpers.artwork import close_artwork
from helpers.style import card
from helpers import updater
from helpers.notifications import send_panel, spawn, close_notifications
from helpers.version import BOT_NAME, STYLED_NAME, VERSION

configure_logging()
log = logging.getLogger('SanaXMusic')


def _ffmpeg_ready():
    if all(shutil.which(tool) for tool in ('ffmpeg', 'ffprobe')):
        return True
    if os.name == 'nt':
        candidates = (
            Path(os.environ.get('LOCALAPPDATA', '')) / 'Microsoft' / 'WinGet' / 'Links',
            Path(os.environ.get('USERPROFILE', '')) / 'scoop' / 'shims',
            Path(os.environ.get('ProgramData', '')) / 'chocolatey' / 'bin',
            Path(os.environ.get('ProgramFiles', '')) / 'ffmpeg' / 'bin',
            Path('C:/ffmpeg/bin'),
        )
        for folder in candidates:
            if (folder / 'ffmpeg.exe').is_file() and (folder / 'ffprobe.exe').is_file():
                os.environ['PATH'] = str(folder) + os.pathsep + os.environ.get('PATH', '')
                return True
    return False


def _ffmpeg_help():
    if os.name == 'nt':
        return ('Install FFmpeg and run START_WINDOWS.bat again: '
                'winget install --id Gyan.FFmpeg -e')
    return 'Install FFmpeg first: sudo apt install -y ffmpeg'


async def startup_notice():
    text = card(f'{STYLED_NAME} is online',
        f'<blockquote>🎧 {STYLED_NAME}\nPrivate Music Edition</blockquote>\n'
        f'<b>Version</b> · {VERSION}\n'
        '<b>Bot</b> · Connected\n<b>Assistant</b> · Connected\n<b>Voice engine</b> · Ready\n\n'
        '♛ Boss, your room is ready for its next track.',
        '<i>Audio · 48 kHz stereo</i>')
    if not Config.LOG_GROUP_ID:
        log.warning('No LOG_GROUP_ID configured; startup notice skipped')
        return
    log.info('Sending startup confirmation to the configured log group…')
    try:
        await send_panel(bot, Config.LOG_GROUP_ID, text)
        log.info('Startup confirmation delivered to log group')
    except Exception as exc:
        log.warning('Startup notice failed (%s). Check LOG_GROUP_ID, bot membership and send permissions.', type(exc).__name__)


async def run_bot():
    Config.validate()
    banner(BOT_NAME, VERSION)
    if not _ffmpeg_ready():
        raise RuntimeError('FFmpeg and FFprobe are required before starting the bot. ' + _ffmpeg_help())
    for directory in ('cache', 'downloads', 'sana_cache'):
        os.makedirs(directory, exist_ok=True)
    try:
        await ping_database()
        log.info('MongoDB connected · %s', Config.DB_NAME)
    except Exception as exc:
        log.warning('MongoDB unreachable (%s); bot will still run without persistent stats', type(exc).__name__)
    bot_started = assistant_started = False
    try:
        log.info('Connecting Telegram bot…')
        await bot.start()
        bot_started = True
        log.info('Bot connected · %s', BOT_NAME)
        log.info('Connecting assistant…')
        await assistant.start()
        assistant_started = True
        log.info('Assistant connected')
        log.info('Preparing voice engine…')
        await voice.start()
        await register_voice_handlers(voice)
        banner(BOT_NAME, VERSION, ready=True)
        log.info('All systems ready · %s', BOT_NAME)
        spawn(startup_notice())
        log.info('Command listener active · /start works in groups and private chat')
        idle_task = asyncio.create_task(idle())
        restart_task = asyncio.create_task(updater.restart_requested.wait())
        try:
            await asyncio.wait({idle_task, restart_task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (idle_task, restart_task):
                task.cancel()
            await asyncio.gather(idle_task, restart_task, return_exceptions=True)
    except Exception:
        log.exception('%s could not complete this session', BOT_NAME)
        raise
    finally:
        log.info('Closing the listening room…')
        # Attempt every cleanup even if one component fails.
        for label, closer in (
            ('Notifications', close_notifications), ('Artwork', close_artwork), ('Catalog', close_catalog), ('Voice', voice.stop),
            ('Assistant', assistant.stop if assistant_started else None),
            ('Bot', bot.stop if bot_started else None),
        ):
            if closer:
                try:
                    if updater.restart_requested.is_set():
                        cleanup = asyncio.create_task(closer())
                        done, _ = await asyncio.wait({cleanup}, timeout=15)
                        if not done:
                            cleanup.cancel()
                            log.warning('%s cleanup timed out during update restart', label)
                        else:
                            cleanup.result()
                    else:
                        await closer()
                except Exception:
                    log.warning('%s cleanup could not finish', label)
        log.info('Session closed · Until the next track')

if __name__ == '__main__':
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    loop.run_until_complete(run_bot())
    if updater.restart_requested.is_set() and updater.restart_python:
        os.execv(updater.restart_python, [updater.restart_python, str(updater.ROOT / 'main.py')])
