"""Normalize Telethon v1 StringSessions into Pyrogram/Pyrofork v2 session strings.

Telethon v1 layout: '1' + urlsafe_b64(dc_id[1B] + ip[4B|16B] + port[2B] + auth_key[256B])
Pyrofork v2 layout: urlsafe_b64(>BI?256sQ?: dc_id, api_id, test_mode, auth_key, user_id, is_bot)

MTProto auth_keys are negotiated during the DH handshake before api_id is ever sent,
so the 256-byte auth_key is identical across libraries. Pyrofork only checks
`bool(storage.user_id())` to skip interactive phone login; the real account identity
is always fetched from Telegram via users.GetFullUser(InputUserSelf()) on start.
"""
import base64
import struct

PYRO_FORMAT = ">BI?256sQ?"
PYRO_OLD_32 = ">B?256sI?"
PYRO_OLD_64 = ">B?256sQ?"


def _clean_session(value: str) -> str:
    text = "".join(str(value or "").split())
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = "".join(text[1:-1].split())
    return text


def is_telethon_session(value: str) -> bool:
    value = _clean_session(value)
    if not value.startswith("1") or len(value) < 300:
        return False
    try:
        raw = base64.urlsafe_b64decode(value[1:] + "=" * (-len(value[1:]) % 4))
    except Exception:
        return False
    return len(raw) in (263, 275)


def telethon_to_pyrogram(session_string: str, api_id: int) -> str:
    session_string = _clean_session(session_string)
    if not session_string or not session_string.startswith("1"):
        raise ValueError("Not a Telethon v1 StringSession")
    try:
        raw = base64.urlsafe_b64decode(session_string[1:] + "=" * (-len(session_string[1:]) % 4))
    except Exception as exc:
        raise ValueError("Invalid Telethon session base64") from exc
    if len(raw) not in (263, 275):
        raise ValueError(f"Invalid Telethon session payload length: {len(raw)}")
    dc_id = raw[0]
    if not 1 <= dc_id <= 5:
        raise ValueError(f"Invalid Telegram DC id in session: {dc_id}")
    auth_key = raw[-256:]
    if not any(auth_key):
        raise ValueError("Telethon session contains an empty auth_key")
    # user_id=1 is a non-zero sentinel: Pyrofork checks only truthiness in connect()
    # to decide whether the session is already authorized, then calls get_me().
    packed = struct.pack(PYRO_FORMAT, dc_id, int(api_id or 0), False, auth_key, 1, False)
    return base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")


def validate_pyrogram_session(session_string: str) -> str:
    """Validate that a non-empty Pyrofork/Pyrogram session string unpacks cleanly."""
    value = _clean_session(session_string)
    if not value:
        return ""
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        if len(value) == 351:
            dc_id, _, auth_key, _, _ = struct.unpack(PYRO_OLD_32, raw)
        elif len(value) == 356:
            dc_id, _, auth_key, _, _ = struct.unpack(PYRO_OLD_64, raw)
        else:
            dc_id, _, _, auth_key, _, _ = struct.unpack(PYRO_FORMAT, raw)
    except Exception as exc:
        raise ValueError(
            "Invalid STRING_SESSION format. Provide a valid Pyrogram/Pyrofork or Telethon v1 session string."
        ) from exc
    if not 1 <= dc_id <= 5 or not any(auth_key):
        raise ValueError("STRING_SESSION contains an invalid DC ID or empty auth key.")
    return value


def normalize_session_string(session_string: str, api_id: int) -> str:
    value = _clean_session(session_string)
    if not value:
        return ""
    if is_telethon_session(value):
        return telethon_to_pyrogram(value, api_id)
    return validate_pyrogram_session(value)
