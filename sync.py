"""Copy a Hermes conversation into the «Спілкування» tab of a KeyCRM card."""
import logging
import time

from . import config, keycrm, transcript
from .widget import WidgetChat

log = logging.getLogger("hybro_crm")


def to_chat(lines, *, widget_token, contact_id, visitor_name):
    """Client lines go in through the widget, Хайбі's as operator replies, in order.
    Returns the KeyCRM conversation id. Raises on failure (caller falls back to a file)."""
    if not lines:
        return None
    crm = keycrm.Internal()
    crm.token()                                   # fail early if the login is wrong
    chat = WidgetChat(widget_token)
    conv = None
    try:
        lines = list(lines)
        if lines[0]["role"] != "client":          # a chat must start with the visitor
            lines.insert(0, {"role": "client", "text": "[початок розмови]"})
        ext = chat.start(visitor_name)
        for ln in lines:
            if ln["role"] == "client":
                chat.send(ln["text"])
                if conv is None:
                    conv = crm.find_conversation(ext)
                    if not conv:
                        raise RuntimeError("KeyCRM did not show the widget conversation")
                if not crm.wait_incoming(conv["id"], ln["text"]):
                    log.warning("hybro-crm: incoming line not seen in time, order may shift")
            else:
                crm.reply(conv["id"], config.BOT_SIGNATURE + ln["text"])
        if contact_id:
            crm.link_contact(conv["id"], contact_id)
        return conv["id"]
    finally:
        chat.close()


SETTLE_SECONDS = 40  # let Хайбі finish the reply with the order number and payment details


def run(session_id, card_id, contact_id, channel, client_name):
    """Background job after the card exists. Never raises."""
    lines = []
    try:
        time.sleep(SETTLE_SECONDS)
        lines = transcript.fetch(session_id)
        token = config.env(config.CHANNELS[channel]["widget_env"])
        if not token or not config.env("KEYCRM_HAIBI_LOGIN"):
            raise RuntimeError("chat sync is not configured (widget token / Хайбі login)")
        conv = to_chat(lines, widget_token=token, contact_id=contact_id,
                       visitor_name=client_name or "Клієнт Хайбі")
        log.info("hybro-crm: card %s chat %s, %d lines", card_id, conv, len(lines))
        return {"chat": conv}
    except Exception as e:  # fallback: the whole conversation as a file on the card
        log.warning("hybro-crm: chat sync failed for card %s: %s", card_id, e)
        try:
            if not lines:
                lines = transcript.fetch(session_id)
            keycrm.attach_text(card_id, f"perepyska-{card_id}.txt",
                               transcript.as_text(lines, f"Переписка з Хайбі ({channel})"))
            return {"file": True, "error": str(e)}
        except Exception as e2:
            log.error("hybro-crm: transcript file failed for card %s: %s", card_id, e2)
            return {"error": f"{e}; file: {e2}"}
