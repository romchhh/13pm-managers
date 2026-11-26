"""Створення ТТН Нової Пошти (InternetDocument) після підтвердження доставки."""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .config import cfg
from .shop import normalize_phone

log = logging.getLogger("nova")

NP_URL = "https://api.novaposhta.ua/v2.0/json/"


async def create_ttn(draft: dict) -> dict:
    missing = []
    if not cfg.nova_api_key:
        missing.append("NOVA_POSHTA_API_KEY")
    for label, val in (
        ("ПІБ", draft.get("name")),
        ("телефон", draft.get("phone")),
        ("місто", draft.get("city_ref")),
        ("відділення", draft.get("warehouse_ref")),
    ):
        if not val:
            missing.append(label)
    items = draft.get("items") or []
    if not items:
        missing.append("товари")
    if missing:
        return {"ok": False, "error": "Не вистачає: " + ", ".join(missing)}

    cost = 0
    for it in items:
        cost += int(it.get("price") or 0) * int(it.get("quantity") or 1)
    seats = max(1, sum(int(it.get("quantity") or 1) for it in items))
    phone = normalize_phone(draft.get("phone"))
    when = datetime.now(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y")
    props = {
        "PayerType": "Recipient",
        "PaymentMethod": "Cash",
        "DateTime": when,
        "CargoType": cfg.nova_cargo_type or "Parcel",
        "Weight": "1",
        "ServiceType": "WarehouseWarehouse",
        "SeatsAmount": str(seats),
        "Description": cfg.nova_description or "Одяг",
        "Cost": str(max(cost, 1)),
        "CitySender": cfg.nova_city_sender_ref,
        "Sender": cfg.nova_sender_ref,
        "SenderAddress": cfg.nova_sender_warehouse_ref,
        "ContactSender": cfg.nova_contact_sender_ref,
        "SendersPhone": cfg.nova_sender_phone,
        "RecipientType": "PrivatePerson",
        "RecipientName": draft["name"],
        "RecipientsPhone": phone,
        "CityRecipient": draft["city_ref"],
        "RecipientAddress": draft["warehouse_ref"],
        "NewAddress": "1",
    }
    body = {
        "apiKey": cfg.nova_api_key,
        "modelName": "InternetDocument",
        "calledMethod": "save",
        "methodProperties": props,
    }
    try:
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.post(NP_URL, json=body)
            data = r.json() if r.content else {}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"Мережа НП: {e}"}
    if not data.get("success"):
        errs = data.get("errors") or data.get("errorCodes") or data.get("warnings") or r.text[:300]
        log.warning("NP TTN failed: %s", errs)
        return {"ok": False, "error": str(errs)}
    doc = (data.get("data") or [{}])[0]
    number = doc.get("IntDocNumber") or doc.get("Number")
    return {"ok": True, "ttn": number, "ref": doc.get("Ref"), "cost": doc.get("CostOnSite")}
