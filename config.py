"""Settings. Secrets come only from env (Hermes → Keys); ids are KeyCRM's own and not secret."""
import os

KEYCRM_API = "https://openapi.keycrm.app/v1"
KEYCRM_INTERNAL = "https://hybro.api.keycrm.app"   # web app API (undocumented)
KEYCRM_WEB = "https://hybro.keycrm.app"
WIDGET_HOST = "https://chat.key.live"              # KeyCRM online-chat widget backend

PRICES_URL = "https://hybro24.github.io/hybro-dealer/prices.json"
PRICES_TTL = 600  # s

STOCK_REPO = "HYBRO24/hybro-stock-data"   # private; token in Hermes Keys: HYBRO_STOCK_TOKEN
STOCK_TTL = 60  # s
ORDER_LEAD_DAYS = 20  # client 22.12: made to order in ~20 days

# KeyCRM ids (read 2026-12-18)
PIPELINES = {
    "hybro":  {"pipeline_id": 1, "status_id": 15},  # HYBRO Towel → «Замовлення сайт»
    "hybrid": {"pipeline_id": 2, "status_id": 85},  # HYBRID → «Замовлення сайт» (client 22.12; was 16 «Новий»)
    "dealer": {"pipeline_id": 5, "status_id": 43},  # Потенційний Дилер → «Новий»
}
# «Заявка на менеджера»: someone only asks for a manager, no order yet (read in KeyCRM 22.12)
LEAD_STATUSES = {"hybro": 2, "hybrid": 17}
HYBRID_SECTIONS = {"hybrid", "hybridc"}
ACCESSORY_SECTIONS = {"trymach", "hachok"}  # holders/hooks never decide the pipeline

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


# ---------- Nova Poshta / waybills ----------
NP_SENDER_CITY = "db5c8902-391c-11dd-90d9-001a92567626"   # Черкаси (CityRef); client to confirm
PAID_STATUSES = {11: "HYBRO Towel → Оплачено", 81: "HYBRID → Оплачено"}  # the manager's «go» for a waybill
# «Оплачено 50%»: made to order, half paid → «in production» message, no waybill yet
HALF_STATUSES = {83: "HYBRO Towel → Оплачено 50%", 84: "HYBRID → Оплачено 50%"}
TTN_POLL_SECONDS = 60
# Packed weight, kg, by the start of the product name (longest prefix wins). Client 21.12; HYBRID 375 — brief R60.
# Unknown models weigh DEFAULT_WEIGHT (owner YDC 21.12); NP re-weighs at the branch anyway.
DEFAULT_WEIGHT = 10
WEIGHTS = {
    "HYBRO S 1L": 5,
    "HYBRO S 1K": 5,   # same panel as 1L (prices.json counts 1K as 1L)
    "HYBRO S 2M": 9,
    "HYBRO S 3M": 11,
    "HYBRID 375": 11,   # client 21.12 (was 10 from the brief)
    "HYBRID 420": 13,
    "HYBRID 550": 19,
}
# Box size, cm (length, width, height), same keys. Flatbox. 3M: client wrote «122 х 498 6» → read as 122×49×6.
SIZES = {
    "HYBRO S 1L": (62, 32, 6),
    "HYBRO S 1K": (62, 32, 6),
    "HYBRO S 2M": (92, 49, 6),
    "HYBRO S 3M": (122, 49, 6),
    "HYBRID 375": (62, 62, 6),
    "HYBRID 420": (47, 92, 6),
    "HYBRID 550": (62, 92, 6),
}
NP_SENDER_CONTACT = "b40b39a6-4057-11f0-a1d5-48df37b921da"   # Сушко В. Ю., as on the latest waybills
NP_SENDER_WAREHOUSE_REF = "7b422fb3-e1b8-11e3-8c4a-0050568002cf"  # Черкаси, відділення №2 (вантажне)
DEFAULT_SIZE = (100, 50, 10)      # cm, for products without a known box; NP re-measures anyway
NP_PAYER = "Recipient"            # client 21.12: delivery is always paid by the client
NP_SENDER_WAREHOUSE = "Черкаси, відділення №2 (вантажне)"   # client 21.12; ref resolved when waybills go live
NP_PACKING_NOTE = "флетбокс"      # client 21.12: always in the shipment's note
NP_SHIP = "next_workday"          # client 21.12: shipped the next working day after payment (Mon–Fri)
NP_SEAT_PER_ITEM = True           # client 21.12: every product is its own box (seat)


def np_sender_city():
    return env("HYBRO_NP_SENDER_CITY") or NP_SENDER_CITY


def ttn_enabled():
    """Off by default: the watcher only logs what it would do."""
    return env("HYBRO_TTN_ENABLED") == "1"


PACKED_WITH = ("ТРИМАЧ", "ГАЧОК")  # holders and hooks ship inside the towel-warmer box (client 22.12)


def _packed(ln):
    return str(ln.get("name") or "").upper().startswith(PACKED_WITH)


def _main_lines(lines):
    """Without holders/hooks, unless the order is only those (then they are the parcel)."""
    main = [l for l in lines if not _packed(l)]
    return main or list(lines)


def seats_of(lines):
    """One box per product: [{name, weight, size}]. Holders/hooks add no seat."""
    out = []
    for ln in _main_lines(lines):
        name = str(ln.get("name") or "").upper()
        keys = [k for k in WEIGHTS if name.startswith(k.upper())]
        key = max(keys, key=len) if keys else None
        sk = [k for k in SIZES if name.startswith(k.upper())]
        for _ in range(int(ln.get("quantity") or 1)):
            out.append({"name": ln.get("name"), "weight": WEIGHTS[key] if key else DEFAULT_WEIGHT,
                        "size": SIZES[max(sk, key=len)] if sk else DEFAULT_SIZE})
    return out


def description_of(lines):
    names = " ".join(str(l.get("name") or "").upper() for l in lines)
    return "Обігрівач" if names.startswith("HYBRID") and "HYBRO" not in names else "Рушникосушка"


def weight_of(lines):
    """[{name, quantity}] → (kg, [names weighed by DEFAULT_WEIGHT because their weight is unknown])."""
    total, assumed = 0.0, []
    for ln in _main_lines(lines):
        name = str(ln.get("name") or "").upper()
        keys = [k for k in WEIGHTS if name.startswith(k.upper())]
        if not keys:
            assumed.append(ln.get("name"))
        kg = WEIGHTS[max(keys, key=len)] if keys else DEFAULT_WEIGHT
        total += kg * int(ln.get("quantity") or 1)
    return total, assumed


BOT_SIGNATURE = ""  # replies are posted from the «Хайбі» KeyCRM user, so no prefix needed


def _env_file(name):
    """This profile's Hermes Keys, read live: a running process does not see keys saved later."""
    try:
        with open(os.path.join(os.environ["HERMES_HOME"], ".env"), encoding="utf-8") as f:
            for line in f:
                k, sep, v = line.strip().partition("=")
                if sep and k.removeprefix("export ").strip() == name:
                    return v.strip().strip("\"'")
    except Exception:
        pass
    return ""


def env(name, default=""):
    v = _env_file(name)
    if v:
        return v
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
