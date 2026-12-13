"""Optional Telegram *user* account listener (MTProto, via Telethon).

Why: the Bot API never delivers messages written by other bots. A normal user account
does see them, so this listener reads the Store Group with your own authorised account
and hands every message to the main app, which returns it to the Main Group.

It only starts when API_ID, API_HASH and TG_SESSION are set.
"""
import asyncio
import os
import threading
import time

STATE = {"status": "disabled", "detail": "Set API_ID, API_HASH and TG_SESSION to enable.", "me": "", "since": 0}


def _set(status, detail="", me=None):
    STATE["status"] = status
    STATE["detail"] = detail
    if me is not None:
        STATE["me"] = me
    STATE["since"] = int(time.time())


def configured():
    return bool(os.environ.get("API_ID") and os.environ.get("API_HASH") and os.environ.get("TG_SESSION"))


def start(on_message, on_edit, get_store_id, get_store_bot, own_bot_id):
    """Start the listener thread. Callbacks run in a worker thread, never on the Telegram loop."""
    if not configured():
        return False
    try:
        import telethon  # noqa: F401
    except Exception as exc:  # pragma: no cover
        _set("error", f"telethon is not installed: {exc}")
        return False
    t = threading.Thread(target=_thread_main, args=(on_message, on_edit, get_store_id, get_store_bot, own_bot_id),
                         name="ayat-userbot", daemon=True)
    t.start()
    return True


def _thread_main(on_message, on_edit, get_store_id, get_store_bot, own_bot_id):
    backoff = 5
    while True:
        try:
            asyncio.run(_main(on_message, on_edit, get_store_id, get_store_bot, own_bot_id))
            backoff = 5
        except Exception as exc:
            _set("error", f"{type(exc).__name__}: {exc}")
        time.sleep(backoff)
        backoff = min(backoff * 2, 300)


async def _main(on_message, on_edit, get_store_id, get_store_bot, own_bot_id):
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession

    _set("connecting", "Connecting to Telegram...")
    client = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["API_ID"]), os.environ["API_HASH"])
    await client.connect()
    if not await client.is_user_authorized():
        _set("error", "TG_SESSION is not logged in. Create a new one with make_session.py.")
        await client.disconnect()
        await asyncio.sleep(300)
        return

    me = await client.get_me()
    label = ("@" + me.username) if getattr(me, "username", None) else (getattr(me, "first_name", "") or str(me.id))
    _set("online", "Listening to the Store Group.", me=label)
    loop = asyncio.get_running_loop()

    async def build(event):
        store_id = get_store_id()
        if store_id is None or event.chat_id != store_id:
            return None
        msg = event.message
        sender = None
        try:
            sender = await event.get_sender()
        except Exception:
            pass
        sender_id = getattr(sender, "id", None)
        if own_bot_id and sender_id == own_bot_id:
            return None  # never loop our own relayed copy back
        if sender_id == me.id:
            return None
        is_bot = bool(getattr(sender, "bot", False))
        username = (getattr(sender, "username", "") or "").lower()
        wanted = (get_store_bot() or "").lstrip("@").lower()
        is_channel_post = bool(getattr(event, "is_channel", False) and not getattr(event, "is_group", False))
        if wanted and not is_channel_post and username != wanted:
            return None
        data = {
            "chat_id": event.chat_id,
            "msg_id": msg.id,
            "reply_to": getattr(msg, "reply_to_msg_id", None),
            "text": msg.message or "",
            "sender_is_bot": is_bot,
            "sender_username": username,
            "media": None,
        }
        return data, msg

    async def download(msg):
        if not (msg.photo or msg.document):
            return None
        size = getattr(getattr(msg, "file", None), "size", 0) or 0
        if size > 20 * 1024 * 1024:
            return {"kind": "too_big"}
        blob = await client.download_media(msg, file=bytes)
        name = getattr(getattr(msg, "file", None), "name", None) or ("photo.jpg" if msg.photo else "file")
        return {"kind": "photo" if msg.photo else "document", "bytes": blob, "name": name}

    @client.on(events.NewMessage(incoming=True))
    async def _new(event):
        built = await build(event)
        if not built:
            return
        data, msg = built
        try:
            data["media"] = await download(msg)
        except Exception as exc:
            data["media"] = {"kind": "error", "detail": str(exc)}
        await loop.run_in_executor(None, on_message, data)

    @client.on(events.MessageEdited(incoming=True))
    async def _edit(event):
        built = await build(event)
        if not built:
            return
        data, _msg = built
        await loop.run_in_executor(None, on_edit, data)

    await client.run_until_disconnected()
    _set("error", "Disconnected, retrying...")
