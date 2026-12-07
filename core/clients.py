import atexit
import logging
from pathlib import Path
from pyrogram import Client, errors
from pytgcalls import PyTgCalls
from pytgcalls.types import Call as GC, GroupCallConfig
from config import Config
from helpers.session_convert import normalize_session_string

log = logging.getLogger(__name__)
SESSION_STRING = normalize_session_string(Config.STRING_SESSION, Config.API_ID)


class AssistantAdapter:
    """Thin facade around the single shared Pyrogram userbot client.

    Running a single MTProto client for both group auto-join and PyTgCalls voice
    streaming prevents duplicate-session BadMsgNotification races and ensures
    freshly joined chats are immediately cached in PyTgCalls' peer storage.
    """

    def __init__(self, userbot: Client):
        self._client = userbot
        self.name = None
        self.username = None
        self.mention = None
        self.id = None

    def _sync_identity(self, me):
        self.name = (me.first_name or "") + (" " + me.last_name if getattr(me, "last_name", None) else "")
        self.username = me.username
        self.mention = me.mention
        self.id = me.id

    async def start(self):
        if not self._client.is_connected:
            await self._client.start()
        me = self._client.me or await self._client.get_me()
        self._sync_identity(me)
        # Warm peer cache with recent dialogs so existing group IDs resolve immediately.
        try:
            async for _ in self._client.get_dialogs(limit=100):
                pass
        except Exception:
            pass

    async def join_chat(self, chat_id):
        return await self._client.join_chat(chat_id)

    async def stop(self):
        try:
            if self._client.is_connected:
                await self._client.stop()
        except Exception:
            pass

    def __getattr__(self, item):
        return getattr(self._client, item)


class BotClient(Client):
    def __init__(self):
        session_dir = Path(Config.SESSION_DIR)
        try:
            session_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            session_dir = Path(".")
        self._session_dir = session_dir
        self.name_display = None
        self.username = None
        self.mention = None
        self.id = None
        super().__init__(
            "SanaXMusicBot",
            api_id=Config.API_ID,
            api_hash=Config.API_HASH,
            bot_token=Config.BOT_TOKEN,
            workdir=str(session_dir),
            plugins=dict(root="plugins"),
        )

    def _purge_session_files(self):
        for suffix in (".session", ".session-journal", ".session-shm", ".session-wal"):
            try:
                (self._session_dir / f"{self.name}{suffix}").unlink(missing_ok=True)
            except OSError:
                pass

    async def start(self):
        try:
            await super().start()
        except (errors.AuthKeyUnregistered, errors.AuthKeyDuplicated, errors.SessionRevoked, errors.UserDeactivated):
            log.warning("Cached bot session in %s expired or became invalid; recreating fresh bot session…", self._session_dir)
            try:
                await super().stop()
            except Exception:
                pass
            self._purge_session_files()
            from pyrogram.storage.file_storage import FileStorage
            self.storage = FileStorage(self.name, self._session_dir)
            self.is_connected = None
            self.is_initialized = None
            await super().start()

        _m = self.me or await self.get_me()
        self.name_display = _m.first_name + (" " + _m.last_name if _m.last_name else "")
        self.username = _m.username
        self.mention = _m.mention
        self.id = _m.id

    async def stop(self):
        try:
            if self.is_connected:
                await super().stop()
        except Exception:
            pass


class VoiceClient:
    def __init__(self, userbot: Client):
        # Must be a direct pyrogram.Client instance so PyTgCalls recognizes its package_name ('pyrogram').
        self.userbot = userbot
        self.vcbot = PyTgCalls(self.userbot, cache_duration=100)
        # auto_start stays off: we create the chat ourselves so a refusal is
        # reported with the account that actually failed.
        self.call_config = GroupCallConfig(auto_start=False)
        self.is_started = False
        atexit.register(self.release_native)

    async def get_call_status(self, chat_id):
        try:
            _ac = await self.vcbot.calls
            _a = _ac.get(chat_id)

            if not _a:
                return "nothing"

            _s = _a.capture

            if _s == GC.Status.PLAYING:
                return "playing"
            elif _s == GC.Status.PAUSED:
                return "paused"
            elif _s == GC.Status.IDLE:
                return "idle"
            else:
                return "unknown"
        except Exception:
            return "nothing"

    async def join_vc(self, _cid, _st=None):
        if not _st:
            return await self.vcbot.play(_cid, config=self.call_config)
        return await self.vcbot.play(_cid, _st, config=self.call_config)

    async def leave_vc(self, _cid):
        return await self.vcbot.leave_call(_cid)

    async def in_call(self, _cid):
        """True when the assistant currently has a session for this chat."""
        try:
            return _cid in {_c.chat_id for _c in (await self.vcbot.calls).values()}
        except Exception:
            return False

    async def mute(self, _cid):
        return await self.vcbot.mute(_cid)

    async def unmute(self, _cid):
        return await self.vcbot.unmute(_cid)

    async def pause_stream(self, _cid):
        return await self.vcbot.pause(_cid)

    async def resume_stream(self, _cid):
        return await self.vcbot.resume(_cid)

    async def mute_stream(self, _cid):
        try:
            return await self.vcbot.mute(_cid)
        except Exception:
            return

    async def unmute_stream(self, _cid):
        try:
            return await self.vcbot.unmute(_cid)
        except Exception:
            return

    async def start(self):
        if Config.STRING_SESSION and not self.is_started:
            await self.vcbot.start()
            self.is_started = True

    def release_native(self):
        # Release native worker threads before Python tears down its runtime.
        try:
            self.vcbot.executor.shutdown(wait=False)
        except Exception:
            pass
        self.vcbot._binding = None

    async def stop(self):
        if self.is_started:
            try:
                for chat_id in list(await self.vcbot.calls):
                    try:
                        await self.leave_vc(chat_id)
                    except Exception:
                        pass
            finally:
                if self.userbot.is_connected:
                    await self.userbot.stop()
                self.is_started = False
        self.release_native()


_shared_userbot = Client(
    "SanaAssistant",
    api_id=Config.API_ID,
    api_hash=Config.API_HASH,
    session_string=SESSION_STRING,
    in_memory=True,
    no_updates=False,
)
assistant = AssistantAdapter(_shared_userbot)
bot = BotClient()
voice = VoiceClient(_shared_userbot)
