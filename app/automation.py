"""Автоповідомлення Meta (реклама / icebreakers / FAQ / commerce) — не вважати ручним режимом."""
from __future__ import annotations

import re
import time

from . import db, style

# Кліки з привітання / питань реклами → той самий інтент «підібрати розмір».
_ICEBREAKER_SIZE = re.compile(
    r"чи\s+є\s+мій\s+розмір"
    r"|допомо(жи|жіть).{0,24}підібр"
    r"|підібр\w*\s+розмір"
    r"|як\s+підібрати\s+розмір"
    r"|хочу\s+замовити\s+зі\s+знижк"
    r"|замовити\s+зі\s+знижк"
    r"|get[\s_]?started",
    re.I,
)

_ASKS_MEASURES = re.compile(
    r"зріст.{0,60}ваг|ваг.{0,60}зріст|"
    r"надішл\w*.{0,40}зріст|напиш\w*.{0,40}зріст|"
    r"підбер\w*.{0,30}розмір|розмір.{0,40}30\s*секунд|відповім\s+одразу",
    re.I,
)

# Шаблони Meta Ads / Instant Reply / commerce (sender=page), не наш бот
_META_AUTO = re.compile(
    r"новинка\s+від\s+бренду|"
    r"надішл\w*\s+зріст,\s*ваг\w*\s+та\s+міст|"
    r"зріст,\s*ваг\w*\s+та\s+міст|"
    r"замовити\s+новою\s+поштою|"
    r"обирайте,?\s+будь\s+ласка,?\s+спосіб\s+оплат|"
    r"ваше\s+замовлення\s+готове\s+до\s+відправк|"
    r"спосіб\s+оплати\s+для\s+(?:вашого\s+)?замовлення|"
    r"щоб\s+правильно\s+підібрати\s+розмір|"
    r"підберемо\s+розмір,?\s+який\s+вам\s+підійде|"
    r"replied\s+to\s+an\s+ad|"
    r"этот\s+чат\s+создан\s+facebook|"
    r"ви\s+відповідаєте\s+на\s+коментар|"
    r"діє\s+знижка\s+на\s+",
    re.I,
)

_ASKS_PAY = re.compile(
    r"спосіб\s+оплат|онлайн\s+оплат|післяплат|"
    r"обирайте,?\s+будь\s+ласка|оберіть\s+(?:зручний\s+)?спосіб",
    re.I,
)

_PRODUCT_FROM_AUTO = re.compile(
    r"wolfhart|вольфхарт|bravo|браво|alpha|альфа|delta|дельта|"
    r"zulu|зулу|charlie|чарлі|olive|олів|softshell|софтшел",
    re.I,
)


def is_size_icebreaker(text: str) -> bool:
    """Кнопка/питання з рекламного привітання про розмір або знижку."""
    return bool(_ICEBREAKER_SIZE.search((text or "").strip()))


# ТТН / картка НП / «дякуємо за замовлення» від менеджера — не FAQ Meta
_SHIPMENT = re.compile(
    r"відправлення\s*:\s*\d{8,}|"
    r"novaposhta\.ua/tracking|novaposhta\.ua|"
    r"номер\s+накладн|накладної|"
    r"(?<!\w)ттн(?!\w)|"
    r"\b20\d{12}\b|"
    r"сума\s+післяплат|"
    r"плановий\s+час\s+доставк|"
    r"відстежити\s+посилк|"
    r"вартість\s+доставки\s*:"
    r"|дякуємо\s+за\s+ваше\s+замовлення|"
    r"вже\s+готуємо\s+до\s+відправк|"
    r"прийде\s+номер\s+накладн",
    re.I,
)


def is_shipment_message(text: str, attachments: list | None = None) -> bool:
    """Менеджер / НП: ТТН, трекінг, картка відправки."""
    blob = (text or "").strip()
    if _SHIPMENT.search(blob):
        return True
    for a in attachments or []:
        if not isinstance(a, dict):
            continue
        bits = " ".join(
            str(a.get(k) or "")
            for k in ("url", "title", "name", "payload", "subtitle")
        )
        if _SHIPMENT.search(bits):
            return True
        # інтерактив з кнопкою «Відстежити»
        if a.get("type") == "interactive":
            for b in (a.get("buttons") or []):
                title = str((b or {}).get("title") or "")
                url = str((b or {}).get("url") or "")
                if "відстеж" in title.lower() or "novaposhta" in url.lower() or _SHIPMENT.search(url):
                    return True
    return False


def mark_shipment_handled(conv_id: int, *, text: str = "", ttn: str | None = None) -> dict:
    """Чернетка: замовлення вже відправлено менеджером — бот мовчить."""
    draft = db.get_draft(conv_id)
    draft["ttn_notified"] = True
    draft["shipment_by_manager"] = True
    draft["order_thanks_sent"] = True
    found = (ttn or "").strip()
    if not found:
        hit = re.search(r"\b(20\d{12})\b", text or "")
        if hit:
            found = hit.group(1)
    if not found:
        for msg in reversed(db.list_messages(conv_id, limit=8)):
            if msg.get("direction") != "out":
                continue
            hit = re.search(r"\b(20\d{12})\b", msg.get("text") or "")
            if hit:
                found = hit.group(1)
                break
    if found:
        draft["ttn"] = found[:32]
    return db.save_draft(conv_id, draft)


def recent_shipment_outbound(messages: list[dict], *, limit: int = 12) -> bool:
    for m in reversed(messages[-limit:]):
        if m.get("direction") != "out":
            continue
        sender = m.get("sender") or ""
        if sender not in ("page", "operator", "bot"):
            continue
        if is_shipment_message(m.get("text") or "", m.get("attachments") or []):
            return True
    return False


def order_fulfilled(draft: dict | None) -> bool:
    d = draft or {}
    return bool(
        d.get("ttn_notified")
        or d.get("shipment_by_manager")
        or d.get("ttn")
        or (d.get("order_thanks_sent") and d.get("payment_notified"))
    )


def is_automated_page_echo(text: str) -> bool:
    """Echo від Meta FAQ / greeting / commerce — це не оператор у ручному інбоксі."""
    t = (text or "").strip()
    if not t:
        return False
    # ТТН / відправка / «замовлення прийняли» від менеджера — не Meta-автоматика
    if is_shipment_message(t):
        return False
    from . import draft_ops
    if draft_ops.is_manager_order_lock(t):
        return False
    low = t.lower()
    if _META_AUTO.search(low) or _ASKS_MEASURES.search(low):
        return True
    for key in (
        "size_ask",
        "size_ask_fast",
        "size_ask_wait",
        "size_help",
        "size_ok",
        "size_ok_product",
        "size_missing",
        "order_ready",
        "order_ready_sized",
        "pay_choose",
        "attachment_clarify",
    ):
        phrase = (style.PHRASES.get(key) or "").strip().lower()
        if phrase and phrase[:36] in low:
            return True
    if "діє знижка" in low and "зріст" in low:
        return True
    if "з радістю допоможу" in low and "зріст" in low:
        return True
    if "підкажу розмір" in low and "зріст" in low:
        return True
    return False


def recently_asked_measurements(messages: list[dict], *, limit: int = 8) -> bool:
    """Чи вже просили зріст/вагу (бот або авто-FAQ сторінки)."""
    for m in messages[-limit:]:
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "")
        if _ASKS_MEASURES.search(body) or ("зріст" in body.lower() and "ваг" in body.lower()):
            return True
    return False


def recently_offered_pay(messages: list[dict], *, limit: int = 10) -> bool:
    for m in messages[-limit:]:
        if m.get("direction") != "out":
            continue
        body = m.get("text") or ""
        if _ASKS_PAY.search(body):
            return True
        atts = m.get("attachments") or []
        for a in atts:
            if not isinstance(a, dict):
                continue
            if a.get("type") == "interactive":
                for b in (a.get("buttons") or []):
                    if str(b.get("payload") or "") in ("PAY_FULL", "PAY_COD"):
                        return True
    return False


def cta_kind(text: str) -> str | None:
    """Тип CTA для антидубля: size_ask / pay_choice / followup."""
    t = (text or "").lower()
    if not t:
        return None
    if _ASKS_PAY.search(t) or "pay_full" in t or "pay_cod" in t:
        return "pay_choice"
    if _ASKS_MEASURES.search(t) or ("зріст" in t and "ваг" in t):
        return "size_ask"
    if "актуально ще" in t or "сьогодні відправили" in t:
        return "followup"
    if "бачу вкладення" in t or "напишіть текстом" in t:
        return "attach_clarify"
    return None


def should_skip_duplicate_cta(conv_id: int, text: str, *, within_sec: int = 240) -> bool:
    """Не слати той самий CTA, якщо page/bot уже питали щойно."""
    kind = cta_kind(text)
    if not kind:
        return False
    history = db.list_messages(conv_id, limit=12)
    now_ts = time.time()
    for m in reversed(history):
        if m.get("direction") != "out":
            continue
        age = now_ts - int(m.get("created_at") or 0)
        if age > within_sec:
            break
        if cta_kind(m.get("text") or "") == kind:
            return True
        # кнопки PAY у вкладенні
        if kind == "pay_choice":
            for a in m.get("attachments") or []:
                if not isinstance(a, dict):
                    continue
                for b in (a.get("buttons") or []):
                    if str(b.get("payload") or "") in ("PAY_FULL", "PAY_COD"):
                        return True
    return False


def absorb_page_echo(conv_id: int, text: str) -> dict:
    """З echo Meta витягнути модель / прапорці в чернетку."""
    draft = db.get_draft(conv_id)
    changed = False
    t = text or ""
    if _ASKS_MEASURES.search(t) or ("зріст" in t.lower() and "ваг" in t.lower()):
        draft["meta_asked_size"] = True
        changed = True
    if _ASKS_PAY.search(t):
        draft["meta_asked_pay"] = True
        draft["payment_choice_sent"] = True
        changed = True
    m = _PRODUCT_FROM_AUTO.search(t)
    if m and not draft.get("interest_product_id"):
        token = m.group(0)
        draft["interest_product_name"] = token.upper() if token.isascii() else token
        # резолв саме за токеном моделі, не за всім текстом («куртка» тягнула Softshell замість WOLFHART)
        try:
            from . import inventory
            found = inventory.resolve_products(token, limit=3)
            rows = found.get("products") or []
            token_l = token.lower()
            pick = None
            for row in rows:
                nm = (row.get("name") or "").lower()
                if token_l in nm or any(
                    k in nm for k in ("wolf", "bravo", "alpha", "delta", "zulu", "charlie", "olive")
                    if k in token_l or token_l in k
                ):
                    pick = row
                    break
            if not pick and rows:
                pick = rows[0]
            if pick:
                draft["interest_product_id"] = pick.get("product_id")
                draft["interest_product_name"] = pick.get("name") or draft["interest_product_name"]
        except Exception:
            pass
        changed = True
    if changed:
        db.save_draft(conv_id, draft)
    return draft
