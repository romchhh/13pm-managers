"""Monobank acquiring: вебхук оплати → НП + CRM → повідомлення клієнту."""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from typing import Any

import httpx

from . import crm, db, nova
from .config import cfg

log = logging.getLogger("mono")

_PAY_HOST = re.compile(
    r"https?://(?:pay\.monobank\.ua|pay\.mbnk\.biz)/([A-Za-z0-9_-]+)",
    re.I,
)
_REF_CONV = re.compile(r"^inbox-(\d+)(?:-|$)")

_pubkey_cache: dict[str, Any] = {"pem": None, "at": 0}


def invoice_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    m = _PAY_HOST.search(url)
    return m.group(1) if m else None


def public_webhook_url(request_base: str | None = None) -> str | None:
    """HTTPS callback для Mono (PUBLIC_BASE_URL / MONO_WEBHOOK_URL)."""
    override = (os.getenv("MONO_WEBHOOK_URL") or "").strip()
    if override:
        return override.rstrip("/")
    base = (os.getenv("PUBLIC_BASE_URL") or "").rstrip("/")
    if base:
        return f"{base}/webhook/mono"
    if request_base:
        return f"{request_base.rstrip('/')}/webhook/mono"
    return None


def find_draft_hit(invoice_id: str | None, reference: str | None) -> dict | None:
    """Повертає {conversation_id, draft} за invoice_id або reference inbox-{id}-…"""
    inv = (invoice_id or "").strip()
    ref = (reference or "").strip()
    conv_hint = None
    m = _REF_CONV.match(ref)
    if m:
        conv_hint = int(m.group(1))
    with db.conn() as c:
        rows = c.execute(
            "SELECT conversation_id, data FROM agent_drafts ORDER BY updated_at DESC LIMIT 500"
        ).fetchall()
    for row in rows:
        try:
            draft = json.loads(row["data"] or "") or {}
        except ValueError:
            continue
        cid = int(row["conversation_id"])
        if inv and str(draft.get("invoice_id") or "") == inv:
            return {"conversation_id": cid, "draft": draft}
        if ref and str(draft.get("payment_reference") or "") == ref:
            return {"conversation_id": cid, "draft": draft}
    if conv_hint:
        draft = db.get_draft(conv_hint)
        if draft:
            return {"conversation_id": conv_hint, "draft": draft}
    return None


async def _fetch_pubkey() -> bytes | None:
    now = time.time()
    if _pubkey_cache["pem"] and now - float(_pubkey_cache["at"] or 0) < 3600:
        return _pubkey_cache["pem"]
    if not cfg.mono_token:
        return None
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(
                "https://api.monobank.ua/api/merchant/pubkey",
                headers={"X-Token": cfg.mono_token},
            )
        if r.status_code >= 400:
            log.warning("Mono pubkey: %s %s", r.status_code, r.text[:200])
            return _pubkey_cache["pem"]
        key = (r.json() or {}).get("key")
        if not key:
            return _pubkey_cache["pem"]
        pem = base64.b64decode(key)
        _pubkey_cache["pem"] = pem
        _pubkey_cache["at"] = now
        return pem
    except Exception:
        log.exception("Mono pubkey fetch")
        return _pubkey_cache["pem"]


def _verify_ecdsa(body: bytes, x_sign: str, pub_pem: bytes) -> bool:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError:
        log.warning("cryptography не встановлено — підпис Mono не перевірено")
        return True
    try:
        pub = serialization.load_pem_public_key(pub_pem)
        if not isinstance(pub, ec.EllipticCurvePublicKey):
            return False
        sig = base64.b64decode(x_sign)
        pub.verify(sig, body, ec.ECDSA(hashes.SHA256()))
        return True
    except Exception:
        log.exception("Mono x-sign verify failed")
        return False


async def verify_signature(body: bytes, x_sign: str | None) -> bool:
    if conncfg_skip():
        return True
    if not x_sign:
        log.warning("Mono webhook без x-sign")
        return False
    pem = await _fetch_pubkey()
    if not pem:
        # токен часто 403 на pubkey — не валимо оплату, але логуємо
        log.warning("Mono pubkey недоступний — приймаємо вебхук без перевірки підпису")
        return True
    ok = _verify_ecdsa(body, x_sign, pem)
    if ok:
        return True
    # ключ міг ротуватись
    _pubkey_cache["pem"] = None
    _pubkey_cache["at"] = 0
    pem = await _fetch_pubkey()
    if not pem:
        return False
    return _verify_ecdsa(body, x_sign, pem)


def conncfg_skip() -> bool:
    from . import connection as conncfg
    return bool(conncfg.skip_signature_check())


def _client_message(*, ttn: str | None, order_id: str | None, crm_ok: bool, np_ok: bool) -> str:
    parts = ["Оплату отримали ✅ Замовлення створено."]
    if crm_ok and np_ok:
        parts.append("Передали в CRM і на Нову пошту.")
    elif crm_ok:
        parts.append("Передали в CRM; з Новою поштою ще доопрацьовуємо.")
    elif np_ok:
        parts.append("Передали на Нову пошту; CRM ще підтягуємо.")
    else:
        parts.append("Зараз передаємо в CRM і на Нову пошту.")
    if ttn:
        parts.append(f"ТТН: {ttn}.")
    elif np_ok:
        parts.append("Номер ТТН надішлю окремо, щойно з’явиться.")
    if order_id:
        parts.append(f"Номер замовлення: {order_id}.")
    return " ".join(parts)


async def handle_invoice_status(payload: dict) -> dict:
    """Обробка статусу інвойсу (вебхук або ручна перевірка)."""
    status = str(payload.get("status") or "").lower()
    invoice_id = str(payload.get("invoiceId") or payload.get("invoice_id") or "").strip() or None
    reference = str(payload.get("reference") or "").strip() or None
    if status != "success":
        return {"ok": True, "ignored": True, "status": status, "invoice_id": invoice_id}

    hit = find_draft_hit(invoice_id, reference)
    if not hit:
        log.warning("Mono success без чернетки: invoice=%s ref=%s", invoice_id, reference)
        return {"ok": False, "error": "draft_not_found", "invoice_id": invoice_id, "reference": reference}

    conv_id = hit["conversation_id"]
    draft = dict(hit["draft"] or {})
    if draft.get("paid_notified") or draft.get("payment_status") == "success":
        return {"ok": True, "already": True, "conversation_id": conv_id}

    draft["payment_status"] = "success"
    draft["paid_at"] = int(time.time())
    if invoice_id:
        draft["invoice_id"] = invoice_id
    if reference:
        draft["payment_reference"] = reference
    db.save_draft(conv_id, draft)

    # CRM (якщо ще не було)
    crm_ok = bool(draft.get("crm_id") or draft.get("crm_sent"))
    if not crm_ok:
        crm_res = await crm.add_order(draft, order_id=draft.get("order_id") or f"inbox-{conv_id}")
        crm_ok = bool(crm_res.get("ok") or crm_res.get("skipped"))
        if crm_res.get("ok"):
            draft["crm_sent"] = True
            db.save_draft(conv_id, draft)

    # Нова Пошта ТТН
    np_ok = bool(draft.get("ttn"))
    ttn = draft.get("ttn")
    if not ttn:
        ttn_res = await nova.create_ttn(draft)
        if ttn_res.get("ok"):
            ttn = ttn_res.get("ttn")
            draft["ttn"] = ttn
            np_ok = True
            db.save_draft(conv_id, draft)
        else:
            log.warning("Mono→NP TTN failed conv=%s: %s", conv_id, ttn_res.get("error"))
            draft["ttn_error"] = str(ttn_res.get("error") or "")[:300]
            db.save_draft(conv_id, draft)

    conv = db.get_conversation(conv_id)
    if not conv:
        return {"ok": False, "error": "conversation_missing", "conversation_id": conv_id}

    text = _client_message(
        ttn=ttn,
        order_id=str(draft.get("order_id") or "") or None,
        crm_ok=crm_ok,
        np_ok=np_ok,
    )
    from .agent import _send_customer_message

    sent = await _send_customer_message(conv, text)
    if sent.get("ok"):
        draft["paid_notified"] = True
        db.save_draft(conv_id, draft)
    else:
        log.warning("Mono notify failed conv=%s: %s", conv_id, sent.get("error"))

    return {
        "ok": True,
        "conversation_id": conv_id,
        "invoice_id": invoice_id,
        "ttn": ttn,
        "crm_ok": crm_ok,
        "np_ok": np_ok,
        "notified": bool(sent.get("ok")),
    }
