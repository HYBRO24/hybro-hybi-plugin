"""Nova Poshta API (https://api.novaposhta.ua/v2.0/json/). Directories, price and date only:
this module never creates a waybill. The key (NP_API_KEY) is optional for these methods."""
import datetime
import logging
import re

from . import config
from .http import request

log = logging.getLogger("hybro_crm")
URL = "https://api.novaposhta.ua/v2.0/json/"
CARGO = "9a68df70-0267-42a8-bb5c-37f427e36ee4"   # «Вантажне відділення»


class NPError(Exception):
    pass


def call(model, method, props, timeout=15):
    r = request("POST", URL, timeout=timeout, data={
        "apiKey": config.env("NP_API_KEY"), "modelName": model,
        "calledMethod": method, "methodProperties": props})
    if not isinstance(r, dict) or not r.get("success"):
        errs = (r or {}).get("errors") if isinstance(r, dict) else r
        raise NPError("; ".join(map(str, errs or ["no answer"]))[:300])
    return r.get("data") or []


def _norm(s):
    return re.sub(r"[\s'’ʼ`-]+", "", (s or "").lower().replace("ё", "е"))


def settlements(name, region=""):
    """Exact-name settlements, filtered by oblast if given. [{title, area, city_ref, settlement_ref, cargo?}]"""
    name = re.sub(r"^(м|с|смт|сел|селище)\.?\s+", "", (name or "").strip(), flags=re.I)
    data = call("Address", "searchSettlements", {"CityName": name, "Limit": "20", "Page": "1"})
    found = (data[0].get("Addresses") if data else None) or []
    exact = [a for a in found if _norm(a.get("MainDescription")) == _norm(name)] or found[:5]
    if region:
        r = _norm(region).replace("область", "").replace("обл.", "").replace("обл", "")
        exact = [a for a in exact if r and (_norm(a.get("Area")).startswith(r[:5]) or
                                            _norm(a.get("Region")).startswith(r[:5]))] or exact
    return [{"title": a.get("Present"), "area": a.get("Area"), "city_ref": a.get("DeliveryCity"),
             "settlement_ref": a.get("Ref"), "warehouses": int(a.get("Warehouses") or 0),
             "address_ok": bool(a.get("AddressDeliveryAllowed"))} for a in exact]


def warehouses(city_ref, cargo_only=True):
    data = call("Address", "getWarehouses", {"CityRef": city_ref, "Limit": "500", "Page": "1"})
    out = [{"number": w.get("Number"), "title": w.get("Description"), "ref": w.get("Ref"),
            "cargo": w.get("TypeOfWarehouse") == CARGO, "working": w.get("WarehouseStatus") == "Working"}
           for w in data]
    return [w for w in out if w["working"] and (w["cargo"] or not cargo_only)]


def streets(settlement_ref, street):
    data = call("Address", "searchSettlementStreets",
                {"StreetName": street, "SettlementRef": settlement_ref, "Limit": "5"})
    found = (data[0].get("Addresses") if data else None) or []
    return [{"title": s.get("Present"), "ref": s.get("SettlementStreetRef")} for s in found]


def price(city_to, weight, cost, to_door=False):
    data = call("InternetDocument", "getDocumentPrice", {
        "CitySender": config.np_sender_city(), "CityRecipient": city_to, "Weight": str(weight),
        "ServiceType": "WarehouseDoors" if to_door else "WarehouseWarehouse",
        "Cost": str(int(cost)), "CargoType": "Cargo", "SeatsAmount": "1"})
    return int(round(float(data[0]["Cost"]))) if data else None


def delivery_date(city_to, to_door=False):
    data = call("InternetDocument", "getDocumentDeliveryDate", {
        "DateTime": datetime.date.today().strftime("%d.%m.%Y"), "CitySender": config.np_sender_city(),
        "CityRecipient": city_to, "ServiceType": "WarehouseDoors" if to_door else "WarehouseWarehouse"})
    d = (data[0].get("DeliveryDate") or {}).get("date", "") if data else ""
    return d[:10] or None


# ---------- waybill (needs NP_API_KEY) ----------

_sender = {}


def sender():
    """{counterparty, contact, phone} of the HYBRO sender, read once from the NP account."""
    if not _sender:
        cp = call("Counterparty", "getCounterparties", {"CounterpartyProperty": "Sender", "Page": "1"})
        if not cp:
            raise NPError("у кабінеті НП немає відправника")
        ref = cp[0]["Ref"]
        people = call("Counterparty", "getCounterpartyContactPersons", {"Ref": ref, "Page": "1"})
        want = config.env("HYBRO_NP_SENDER_CONTACT") or config.NP_SENDER_CONTACT
        person = next((p for p in people if p.get("Ref") == want), people[0] if people else None)
        if not person:
            raise NPError("у відправника немає контактної особи")
        _sender.update(counterparty=ref, contact=person["Ref"], phone=person.get("Phones"))
    return dict(_sender)


def split_name(full):
    """«Прізвище Ім'я По батькові» (3 words) or «Ім'я Прізвище» (2) → (first, middle, last)."""
    w = [x for x in re.split(r"\s+", (full or "").strip()) if x]
    if len(w) >= 3:
        return w[1], " ".join(w[2:]), w[0]
    if len(w) == 2:
        return w[0], "", w[1]
    raise NPError("для ТТН потрібні ім'я та прізвище отримувача")


def recipient(name, phone):
    first, middle, last = split_name(name)
    d = call("Counterparty", "save", {
        "FirstName": first, "MiddleName": middle, "LastName": last, "Phone": phone.lstrip("+"),
        "Email": "", "CounterpartyType": "PrivatePerson", "CounterpartyProperty": "Recipient"})
    r = d[0]
    contact = ((r.get("ContactPerson") or {}).get("data") or [{}])[0].get("Ref")
    if not contact:
        raise NPError("НП не повернула контактну особу отримувача")
    return r["Ref"], contact


def address(counterparty, street_ref, house, flat=""):
    d = call("Address", "save", {"CounterpartyRef": counterparty, "StreetRef": street_ref,
                                 "BuildingNumber": house, "Flat": flat, "Note": ""})
    return d[0]["Ref"]


def next_workday(today=None):
    d = (today or datetime.date.today()) + datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d


def create(*, delivery, recipient_name, recipient_phone, seats, cost, description, marker):
    """One waybill. seats: [{weight, size: (l, w, h)}]. Returns {number, ref, delivery_cost, date}."""
    s = sender()
    rec_ref, contact = recipient(recipient_name, recipient_phone)
    door = delivery.get("kind") == "address"
    rec_addr = (address(rec_ref, delivery["street_ref"], delivery["house"], delivery.get("flat", ""))
                if door else delivery["warehouse_ref"])
    weight = round(sum(x["weight"] for x in seats), 2)
    options = [{"volumetricLength": str(l), "volumetricWidth": str(w), "volumetricHeight": str(h),
                "volumetricVolume": str(round(l * w * h / 1e6, 4)), "weight": str(x["weight"])}
               for x in seats for (l, w, h) in [x["size"]]]
    d = call("InternetDocument", "save", {
        "PayerType": config.NP_PAYER, "PaymentMethod": "Cash",
        "DateTime": next_workday().strftime("%d.%m.%Y"),
        "CargoType": "Cargo" if any(x["weight"] > 30 for x in seats) else "Parcel",
        "Weight": str(weight), "SeatsAmount": str(len(seats)), "OptionsSeat": options,
        "ServiceType": "WarehouseDoors" if door else "WarehouseWarehouse",
        "Description": description, "Cost": str(int(cost)),
        "AdditionalInformation": config.NP_PACKING_NOTE, "InfoRegClientBarcodes": marker,
        "CitySender": config.np_sender_city(), "Sender": s["counterparty"],
        "SenderAddress": config.env("HYBRO_NP_SENDER_WAREHOUSE") or config.NP_SENDER_WAREHOUSE_REF,
        "ContactSender": s["contact"], "SendersPhone": s["phone"],
        "CityRecipient": delivery["city_ref"], "Recipient": rec_ref, "RecipientAddress": rec_addr,
        "ContactRecipient": contact, "RecipientsPhone": recipient_phone.lstrip("+")}, timeout=40)
    r = d[0]
    return {"number": r.get("IntDocNumber"), "ref": r.get("Ref"),
            "delivery_cost": r.get("CostOnSite"), "date": r.get("EstimatedDeliveryDate")}


def find(marker, days=10):
    """Waybill made earlier with this marker (after a lost answer). Number or None."""
    today = datetime.date.today()
    d = call("InternetDocument", "getDocumentList", {
        "DateTimeFrom": (today - datetime.timedelta(days=days)).strftime("%d.%m.%Y"),
        "DateTimeTo": (today + datetime.timedelta(days=7)).strftime("%d.%m.%Y"), "GetFullList": "1"}, timeout=40)
    hit = next((x for x in d if x.get("InfoRegClientBarcodes") == marker), None)
    return hit.get("IntDocNumber") if hit else None
