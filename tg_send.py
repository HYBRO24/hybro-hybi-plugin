"""Send one Telegram message from the company account, by phone number. Runs under the Telethon
venv of the MTProto bridge (~/tg-mtproto/.venv), NOT inside Hermes: the plugin calls it as a
subprocess. Uses its own session file (not the bridge's company.session, which is locked while
the bridge runs).

stdin:  {"phone": "+380…", "text": "…", "session": "/abs/path/hybi-notify", "name": "Клієнт"}
env:    TG_API_ID, TG_API_HASH
stdout: {"ok": true} | {"ok": false, "error": "NOT_AUTHORIZED" | "NO_TELEGRAM" | "FLOOD" | "…"}
Never prints keys or the session.
"""
import asyncio
import json
import os
import random
import sys


async def main(req):
    from telethon import TelegramClient, errors, functions, types  # noqa: needs the bridge venv
    client = TelegramClient(req["session"], int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"],
                            receive_updates=False)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            return {"ok": False, "error": "NOT_AUTHORIZED"}
        r = await client(functions.contacts.ImportContactsRequest([types.InputPhoneContact(
            client_id=random.randrange(1, 2**31), phone=req["phone"],
            first_name=(req.get("name") or "Клієнт HYBRO")[:60], last_name="")]))
        if not r.users:
            return {"ok": False, "error": "NO_TELEGRAM"}   # not on Telegram or hidden by privacy
        await client.send_message(r.users[0], req["text"], link_preview=False)
        return {"ok": True}
    except errors.FloodWaitError as e:
        return {"ok": False, "error": f"FLOOD_WAIT {e.seconds}s"}
    except errors.PeerFloodError:
        return {"ok": False, "error": "FLOOD"}            # Telegram limits messages to strangers
    except errors.RPCError as e:
        return {"ok": False, "error": type(e).__name__}
    finally:
        await client.disconnect()


if __name__ == "__main__":
    try:
        out = asyncio.run(main(json.load(sys.stdin)))
    except Exception as e:
        out = {"ok": False, "error": type(e).__name__}
    print(json.dumps(out))
