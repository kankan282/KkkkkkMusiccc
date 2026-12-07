"""Presentation identity is based exclusively on the configured numeric owner ID."""
from html import escape


def _owner_fallback():
    try:
        from config import Config
        return str(getattr(Config, 'OWNER_NAME', 'Boss') or 'Boss')[:40]
    except Exception:
        return 'Boss'


def owner_display_name(user=None):
    if user and getattr(user, 'first_name', None):
        return str(user.first_name).strip()[:40] or _owner_fallback()
    return _owner_fallback()


def is_owner(user):
    from config import Config
    owner_id = getattr(Config, 'OWNER_ID', 0)
    return bool(owner_id and user and user.id == owner_id)


def selection_name(user):
    if is_owner(user):
        return f'♛ {owner_display_name(user)} · Owner'
    return f'@{user.username}' if user.username else user.first_name


def owner_username():
    try:
        from config import Config
        return str(getattr(Config, 'OWNER_USERNAME', '') or '').strip()[:40]
    except Exception:
        return ''


def owner_note(user):
    if not is_owner(user):
        return ''
    uname = owner_username()
    suffix = f' ({escape(uname)})' if uname else ''
    return f'<i>♛ {escape(owner_display_name(user))}{suffix} · 𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂 Owner</i>'


def owner_text(text):
    # Owner-only command plugins use Markdown; no dynamic user input here.
    return '**♛ 𝐒𝐀𝐍𝐀 ✘ 𝐌𝐔𝐒𝐈𝐂 · Owner Desk**\n\n' + text


def owner_mention(user):
    uid = getattr(user, 'id', None)
    if uid:
        return f'<a href="tg://user?id={uid}">{escape(owner_display_name(user))}</a>'
    return escape(owner_display_name(user))
