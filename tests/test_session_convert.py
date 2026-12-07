import base64
import os
import struct
import unittest
from unittest.mock import patch

from pyrogram.storage.memory_storage import MemoryStorage
from helpers.session_convert import is_telethon_session, normalize_session_string, telethon_to_pyrogram


class SessionConvertTests(unittest.IsolatedAsyncioTestCase):
    def make_telethon_ipv4(self):
        key = bytes((i % 255) + 1 for i in range(256))
        raw = struct.pack(">B4sH256s", 5, bytes([91, 108, 56, 130]), 443, key)
        return "1" + base64.urlsafe_b64encode(raw).decode().rstrip("="), key

    async def test_telethon_ipv4_converts_with_identical_auth_key(self):
        telethon, key = self.make_telethon_ipv4()
        self.assertTrue(is_telethon_session(telethon))
        converted = normalize_session_string(telethon, 27927621)
        self.assertFalse(converted.startswith("1"))
        storage = MemoryStorage("test", session_string=converted)
        await storage.open()
        self.assertEqual(await storage.dc_id(), 5)
        self.assertEqual(await storage.api_id(), 27927621)
        self.assertEqual(await storage.auth_key(), key)
        self.assertTrue(bool(await storage.user_id()))
        self.assertFalse(await storage.is_bot())

    async def test_telethon_ipv6_converts(self):
        key = b"\xab" * 256
        raw = struct.pack(">B16sH256s", 2, bytes(16), 443, key)
        telethon = "1" + base64.urlsafe_b64encode(raw).decode().rstrip("=")
        converted = telethon_to_pyrogram(telethon, 12345)
        storage = MemoryStorage("test6", session_string=converted)
        await storage.open()
        self.assertEqual(await storage.dc_id(), 2)
        self.assertEqual(await storage.auth_key(), key)

    def test_pyrogram_and_empty_pass_through(self):
        valid_pyro = base64.urlsafe_b64encode(
            struct.pack(">BI?256sQ?", 5, 27927621, False, b"\x42" * 256, 1, False)
        ).decode().rstrip("=")
        self.assertEqual(normalize_session_string(f'  "{valid_pyro}"\n', 1), valid_pyro)
        self.assertEqual(normalize_session_string("", 1), "")
        with self.assertRaises(ValueError):
            normalize_session_string("not-a-valid-session-string", 1)

    def test_invalid_telethon_rejected(self):
        bad = "1" + base64.urlsafe_b64encode(b"\x09" + b"\x00" * 262).decode()
        with self.assertRaises(ValueError):
            telethon_to_pyrogram(bad, 1)


class HardcodedConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_required_values_hardcoded_and_valid_without_env(self):
        env_blocklist = ("API_ID", "API_HASH", "BOT_TOKEN", "STRING_SESSION", "MONGO_URL", "OWNER_ID")
        saved = {k: os.environ.pop(k) for k in env_blocklist if k in os.environ}
        import base64, struct, importlib
        dummy_pyro = base64.urlsafe_b64encode(struct.pack(">BI?256sQ?", 5, 27927621, False, b"\x42"*256, 1, False)).decode().rstrip("=")
        os.environ.update({"API_HASH": "0"*32, "BOT_TOKEN": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefg", "MONGO_URL": "mongodb+srv://wpmandi:dummy@cluster0.eiuktwp.mongodb.net/", "STRING_SESSION": dummy_pyro})
        import config as _cfg; importlib.reload(_cfg)
        try:
            from config import Config
            Config.validate()
            self.assertEqual(Config.missing_required(), [])
            self.assertEqual(Config.API_ID, 27927621)
            self.assertEqual(Config.OWNER_ID, 8954471152)
            self.assertEqual(Config.OWNER_USERNAME, "@Botastra")
            self.assertRegex(Config.API_HASH, r"^[0-9a-f]{32}$")
            self.assertRegex(Config.BOT_TOKEN, r"^\d+:[A-Za-z0-9_-]{30,}$")
            self.assertTrue(Config.MONGO_URL.startswith("mongodb+srv://wpmandi:"))
            self.assertIn("@cluster0.eiuktwp.mongodb.net/", Config.MONGO_URL)
            self.assertNotRegex(Config.MONGO_URL, r"[<>\s]")

            from core.clients import SESSION_STRING
            storage = MemoryStorage("hardcoded", session_string=SESSION_STRING)
            await storage.open()
            self.assertEqual(await storage.dc_id(), 5)
            self.assertEqual(await storage.api_id(), Config.API_ID)
            self.assertEqual(len(await storage.auth_key()), 256)
            self.assertTrue(bool(await storage.user_id()))
        finally:
            os.environ.update(saved)
