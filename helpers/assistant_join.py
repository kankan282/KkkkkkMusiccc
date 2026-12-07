"""Ensure the playback account can access a group before starting audio."""
import logging

from pyrogram import errors
from pyrogram.enums import ChatMemberStatus
from helpers.catalog import MusicError

log = logging.getLogger(__name__)


async def _assistant_is_member(assistant, chat_id):
    """Ask the assistant's own session whether it can see this chat."""
    get_chat = getattr(assistant, 'get_chat', None)
    if not callable(get_chat):
        return False
    try:
        await get_chat(chat_id)
        return True
    except Exception:
        return False


async def _ensure_peer_cached(bot, assistant, chat):
    """Make sure the assistant's in-memory storage knows this group's access_hash."""
    resolve = getattr(assistant, 'resolve_peer', None)
    if not callable(resolve):
        return
    try:
        await resolve(chat.id)
        return
    except Exception:
        pass
    username = getattr(chat, 'username', None)
    get_chat = getattr(assistant, 'get_chat', None)
    if username and callable(get_chat):
        try:
            await get_chat(username)
            return
        except Exception:
            pass
    if callable(get_chat):
        try:
            invite = await bot.create_chat_invite_link(chat.id, name='SANA X MUSIC peer sync', creates_join_request=False)
            try:
                await get_chat(invite.invite_link)
            finally:
                try:
                    await bot.revoke_chat_invite_link(chat.id, invite.invite_link)
                except errors.RPCError:
                    pass
        except Exception:
            pass


async def ensure_assistant_joined(bot, assistant, chat):
    # The bot already knows this chat. A non-member assistant may not have its
    # access hash and can raise PeerIdInvalid instead of UserNotParticipant.
    # Every failure here is "cannot confirm membership", never "must join":
    # the invite below decides, and Telegram gives the real answer.
    try:
        member = await bot.get_chat_member(chat.id, assistant.id)
    except errors.UserNotParticipant:
        member = None
    except errors.PeerIdInvalid:
        # Unknown peer: it may still be a member. Do not force a re-invite.
        log.info('Assistant peer unknown in %s; verifying via its own session', chat.id)
        if await _assistant_is_member(assistant, chat.id):
            await _ensure_peer_cached(bot, assistant, chat)
            return
        member = None
    except (errors.ChatAdminRequired, errors.ChatWriteForbidden):
        # A non-admin bot cannot inspect members at all. Skip ahead: the
        # invite step raises a precise, actionable error when it fails.
        log.info('Cannot inspect members of %s (bot is not admin); trying the invite', chat.id)
        member = None
    except errors.RPCError as exc:
        log.info('Member lookup failed in %s (%s)', chat.id, type(exc).__name__)
        member = None
    if member and member.status == ChatMemberStatus.BANNED:
        raise MusicError('The assistant is banned from this group. Unban it, then use /play again.')
    if member and member.status not in (ChatMemberStatus.LEFT, ChatMemberStatus.RESTRICTED):
        await _ensure_peer_cached(bot, assistant, chat)
        return
    if member and member.status == ChatMemberStatus.RESTRICTED and member.is_member:
        await _ensure_peer_cached(bot, assistant, chat)
        return
    try:
        me = await bot.get_chat_member(chat.id, 'me')
        if me.status != ChatMemberStatus.OWNER and (
            me.status != ChatMemberStatus.ADMINISTRATOR
            or not me.privileges or not me.privileges.can_invite_users
        ):
            raise MusicError('Make the bot an admin with Invite Users permission so it can automatically join the assistant.')
        # A separate link avoids rotating the group's existing primary link.
        invite = await bot.create_chat_invite_link(chat.id, name='SANA X MUSIC assistant', creates_join_request=False)
        try:
            try:
                await assistant.join_chat(invite.invite_link)
            except errors.UserAlreadyParticipant:
                pass
            except errors.InviteRequestSent:
                await bot.approve_chat_join_request(chat.id, assistant.id)
        finally:
            try:
                await bot.revoke_chat_invite_link(chat.id, invite.invite_link)
            except errors.RPCError:
                pass
    except errors.ChatAdminRequired as exc:
        raise MusicError('Give the bot Invite Users permission, then use /play again.') from exc
    except errors.UserBannedInChannel as exc:
        raise MusicError('The assistant is banned from this group. Unban it, then use /play again.') from exc
    except errors.FloodWait as exc:
        raise MusicError(f'Telegram asks the assistant to wait {exc.value} seconds before joining. Try again after that.') from exc
