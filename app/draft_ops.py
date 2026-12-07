"""Відновлення чернетки замовлення з контексту діалогу (interest / історія)."""
from __future__ import annotations

import re
from typing import Any

from . import db, inventory

_PRODUCT_OUT = re.compile(
    r"(?:бачу|беремо|перевірили)[^.!\n]{0,40}?"
    r"(штани|куртк\w*|худі|кофт\w*|wolfhart|bravo|alpha|delta|zulu|зулу|charlie|softshell)"
    r"[^.!\n]{0,60}",
    re.I,
)


def ensure_items_from_interest(draft: dict) -> dict:
    """Якщо є interest + розмір, але немає items — підняти в позицію замовлення."""
    d = dict(draft or {})
    if d.get("items"):
        return d
    pid = d.get("interest_product_id")
    size = d.get("fit_size")
    if not pid or not size:
        return d
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return d
    prod = db.get_catalog_product(pid_i) or {}
    d["items"] = [{
        "product_id": pid_i,
        "name": prod.get("name") or d.get("interest_product_name"),
        "price": prod.get("price"),
        "quantity": 1,
        "size": size,
    }]
    if prod.get("name"):
        d["interest_product_name"] = prod.get("name")
    return d


def recover_interest_from_history(history: list[dict], draft: dict | None = None) -> dict:
    """Витягнути модель з останніх out («Бачу Штани BRAVO») якщо в чернетці порожньо."""
    d = dict(draft or {})
    if d.get("interest_product_id") or d.get("items"):
        return d
    for m in reversed(history[-16:]):
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "").strip()
        if not body:
            continue
        # спочатку точний resolve по рядку з «Бачу …»
        blob = body
        m_out = _PRODUCT_OUT.search(body)
        if m_out:
            blob = m_out.group(0)
        found = inventory.resolve_products(blob, limit=3)
        rows = found.get("products") or []
        if not rows:
            continue
        pick = rows[0]
        # якщо в тексті є конкретна модель — візьми її
        low = body.lower()
        for row in rows:
            nm = (row.get("name") or "").lower()
            if any(tok in low and tok in nm for tok in (
                "bravo", "браво", "wolf", "alpha", "альфа", "delta", "дельта",
                "zulu", "зулу", "charlie", "softshell",
            )):
                pick = row
                break
        d["interest_product_id"] = pick.get("product_id")
        d["interest_product_name"] = pick.get("name")
        return d
    return d


def sync_draft_product(conv_id: int, history: list[dict] | None = None) -> dict:
    """Оновити чернетку: recover interest → items з fit_size."""
    history = history if history is not None else db.list_messages(conv_id, limit=24)
    draft = db.get_draft(conv_id)
    draft = recover_interest_from_history(history, draft)
    draft = ensure_items_from_interest(draft)
    return db.save_draft(conv_id, draft)


def order_in_progress(draft: dict | None) -> bool:
    """Клієнт уже в оформленні (контакти / оплата / підтвердження)."""
    d = draft or {}
    if d.get("payment_notified") or d.get("order_confirmed") or d.get("order_thanks_sent"):
        return True
    if d.get("phone") and (d.get("items") or d.get("interest_product_id")):
        return True
    if d.get("delivery_raw") and (d.get("items") or d.get("interest_product_id") or d.get("fit_size")):
        return True
    return False


def is_manager_order_lock(text: str) -> bool:
    """Менеджер вручну підтвердив/закрив замовлення в Meta."""
    t = (text or "").strip().lower()
    if not t:
        return False
    return bool(re.search(
        r"замовлення\s+прийнял|"
        r"замовлення\s+оформлен|"
        r"завтра\s+відправим|"
        r"відправимо\s+вам\s*ттн|"
        r"вибачте[,\s]+то\s+бот|"
        r"це\s+бот\s+автоматич|"
        r"не\s+звертайте\s+уваг|"
        r"менеджер\s+підтверд",
        t,
        re.I,
    ))
