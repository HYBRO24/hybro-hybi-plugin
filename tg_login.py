"""One-time QR login of the plugin's own Telegram session (same company account, another «device»).

Run on the Hermes server (coach / Digispec), with the bridge venv:
    ~/tg-mtproto/.venv/bin/python -I <plugin dir>/tg_login.py
Writes the QR to ~/tg-mtproto/cache/hybi_notify_qr.png and prints QR_READY; scan it from the
company phone: Settings → Devices → Link Desktop Device. Prints LOGGED_IN when done.
Keys TG_API_ID / TG_API_HASH (and TG_2FA_PASSWORD if the account has one) come from the env,
the same .env the bridge uses. Does not touch company.session, so the bridge keeps running.
"""
import asyncio
import os
from pathlib import Path

HOME = Path(os.getenv("HYBRO_TG_DIR", Path.home() / "tg-mtproto"))
SESSION = str(HOME / "hybi-notify")


def env(name):
    if os.getenv(name):
        return os.environ[name]
    for f in (Path(os.getenv("HERMES_HOME", Path.home() / ".hermes")) / ".env", Path.home() / ".hermes" / ".env"):
        try:
            for line in f.read_text().splitlines():
                if line.startswith(name + "="):
                    v = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if v:
                        return v
        except OSError:
            pass
    return ""


async def main():
    import qrcode
    from telethon import TelegramClient, errors
    client = TelegramClient(SESSION, int(env("TG_API_ID")), env("TG_API_HASH"), receive_updates=False)
    await client.connect()
    if await client.is_user_authorized():
        print("LOGGED_IN (already)")
        return
    png = HOME / "cache" / "hybi_notify_qr.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    qr = await client.qr_login()
    for _ in range(10):
        qrcode.make(qr.url).save(png)
        print("QR_READY", png, flush=True)
        try:
            await qr.wait(30)
            break
        except asyncio.TimeoutError:
            await qr.recreate()
        except errors.SessionPasswordNeededError:
            await client.sign_in(password=env("TG_2FA_PASSWORD"))
            break
    png.unlink(missing_ok=True)
    for f in HOME.glob("hybi-notify.session*"):
        f.chmod(0o600)
    print("LOGGED_IN" if await client.is_user_authorized() else "QR_EXPIRED_NOT_SCANNED")
    await client.disconnect()


asyncio.run(main())
