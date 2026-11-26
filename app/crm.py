"""LP-CRM addNewOrder — лише якщо сайт сам не повернув crm id."""
from __future__ import annotations

import logging

import httpx

from .config import cfg
from .shop import normalize_phone

log = logging.getLogger("crm")


async def add_order(draft: dict, *, order_id: str) -> dict:
    if not cfg.lp_crm_api_url or not cfg.lp_crm_api_key:
        return {"ok": False, "skipped": True, "error": "LP-CRM не налаштований"}
    items = draft.get("items") or []
    form: dict[str, str] = {
        "key": cfg.lp_crm_api_key,
        "order_id": order_id,
        "country": cfg.lp_crm_country or "UA",
        "office": cfg.lp_crm_office or "1",
        "site": cfg.lp_crm_site_host,
        "bayer_name": draft.get("name") or "",
        "phone": normalize_phone(draft.get("phone")),
        "delivery": " ".join(filter(None, [draft.get("city_name"), draft.get("warehouse_name")])),
        "comment": "13pm Meta Inbox",
    }
    for i, it in enumerate(items):
        form[f"products[{i}][product_id]"] = str(it.get("crm_product_id") or cfg.lp_crm_default_product_id or "1")
        form[f"products[{i}][price]"] = str(it.get("price") or 0)
        form[f"products[{i}][count]"] = str(it.get("quantity") or 1)
        form[f"products[{i}][name]"] = it.get("name") or ""
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(cfg.lp_crm_api_url, data=form)
            text = r.text[:500]
    except httpx.HTTPError as e:
        return {"ok": False, "error": str(e)}
    ok = r.status_code < 400 and "error" not in text.lower()[:80]
    if not ok:
        log.info("LP-CRM: %s %s", r.status_code, text[:200])
    return {"ok": ok, "status": r.status_code, "body": text}
