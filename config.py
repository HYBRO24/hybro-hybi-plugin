"""Settings. Secrets come only from env (Hermes → Keys); ids are KeyCRM's own and not secret."""
import os

KEYCRM_API = "https://openapi.keycrm.app/v1"
KEYCRM_INTERNAL = "https://hybro.api.keycrm.app"   # web app API (undocumented)
KEYCRM_WEB = "https://hybro.keycrm.app"
WIDGET_HOST = "https://chat.key.live"              # KeyCRM online-chat widget backend

PRICES_URL = "https://hybro24.github.io/hybro-dealer/prices.json"
PRICES_TTL = 600  # s

# KeyCRM ids (read 2026-12-18)
PIPELINES = {
    "hybro":  {"pipeline_id": 1, "status_id": 15},  # HYBRO Towel → «Замовлення сайт»
    "hybrid": {"pipeline_id": 2, "status_id": 16},  # HYBRID → «Новий»
    "dealer": {"pipeline_id": 5, "status_id": 43},  # Потенційний Дилер → «Новий»
}
HYBRID_SECTIONS = {"hybrid", "hybridc"}

# per channel: KeyCRM source + chat channel widget
# Telegram has no KeyCRM widget/source of its own yet: it falls back to the site's
# (the card's summary and the visitor name say «Telegram»). Set HYBRO_TG_SOURCE_ID and
# KEYCRM_TG_WIDGET_TOKEN in Hermes Keys once a separate source and widget exist.
CHANNELS = {
    "site":     {"source_id": 4, "label": "сайт",     "widget_env": ("KEYCRM_WIDGET_TOKEN",)},
    "telegram": {"source_id": 4, "label": "Telegram", "source_env": "HYBRO_TG_SOURCE_ID",
                 "widget_env": ("KEYCRM_TG_WIDGET_TOKEN", "KEYCRM_WIDGET_TOKEN")},
}


def source_id(channel):
    ch = CHANNELS[channel]
    v = env(ch["source_env"]) if ch.get("source_env") else ""
    return int(v) if str(v).strip().isdigit() else ch["source_id"]


def widget_token(channel):
    for name in CHANNELS[channel]["widget_env"]:
        v = env(name)
        if v:
            return v
    return ""


BOT_SIGNATURE = ""  # replies are posted from the «Хайбі» KeyCRM user, so no prefix needed


def env(name, default=""):
    try:  # Hermes secret scope (per profile) when available
        from agent.secret_scope import get_secret  # type: ignore
        v = get_secret(name)
        if v:
            return v
    except Exception:
        pass
    return os.getenv(name, default)


def hermes_api():
    """Where to read the conversation from: this profile's own API server."""
    return (env("HYBRO_HERMES_API_URL", "https://48-hybie.f.digispec.ai").rstrip("/"),
            env("HYBRO_HERMES_API_KEY") or env("API_SERVER_KEY"))
