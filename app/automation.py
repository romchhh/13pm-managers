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
    r"без\s+проблем.{0,40}надішл\w*.{0,40}зріст|"
    r"з\s+радістю.{0,80}(?:надішл|напиш)\w*.{0,40}зріст|"
    r"підберу\s+розмір,?\s+щоб\s+сів|"
    r"відповім\s+одразу|"
    r"замовити\s+новою\s+поштою|"
    r"обирайте,?\s+будь\s+ласка,?\s+спосіб\s+оплат|"
    r"ваше\s+замовлення\s+готове\s+до\s+відправк|"
    r"спосіб\s+оплати\s+для\s+(?:вашого\s+)?замовлення|"
    r"щоб\s+правильно\s+підібрати\s+розмір|"
    r"replied\s+to\s+an\s+ad|"
    r"этот\s+чат\s+создан\s+facebook|"
    r"ви\s+відповідаєте\s+на\s+коментар|"
    r"діє\s+знижка\s+на\s+",
    re.I,
)

# Явний менеджер / відділ продажів у Meta Inbox (не FAQ)
_MANAGER_MARKER = re.compile(
    r"🟩|"
    r"^\s*продаж[иі]\b|"
    r"відділ\s+продаж|"
    r"менеджер\s+(?:зв|напи|підключ)|"
    r"перев[еі]р(ю|имо|или)\s+менеджер|"
    r"вибачте[,\s].{0,40}бот|"
    r"не\s+звертайте\s+уваг|"
    r"це\s+бот|"
    r"поки\s+немає|"
    r"немає\s+вашого\s+розмір|"
    r"немає\s+за\s+вашими\s+параметр|"
    r"максимальн\w*\s+4\s*хл|"
    r"максимум\s*4|максимум\s*5|"
    r"відшива\w*|індивідуальн\w*.{0,24}опт|"
    r"зможу\s+вам\s+повідомити",
    re.I,
)

_ASKS_PAY = re.compile(
    r"спосіб\s+оплат|онлайн\s+оплат|післяплат|"
    r"обирайте,?\s+будь\s+ласка|оберіть\s+(?:зручний\s+)?спосіб",
    re.I,
)

_PRODUCT_FROM_AUTO = re.compile(
    r"wolfhart|вольфхарт|bravo|браво|alpha|альф\w*|delta|дельт\w*|"
    r"zulu|зулу|charlie|чарлі|olive|олів|softshell|софтшел",
    re.I,
)


def is_size_icebreaker(text: str) -> bool:
    """Кнопка/питання з рекламного привітання про розмір або знижку."""
    return bool(_ICEBREAKER_SIZE.search((text or "").strip()))


# Реальна відправка: ТТН / трекінг НП (без мʼяких «дякуємо» — вони блокували нові продажі)
_SHIPMENT = re.compile(
    r"відправлення\s*:\s*\d{8,}|"
    r"novaposhta\.ua/tracking|"
    r"номер\s+накладн|"
    r"(?<!\w)ттн(?!\w)|"
    r"\b20\d{12}\b|"
    r"плановий\s+час\s+доставк|"
    r"відстежити\s+посилк",
    re.I,
)
_TTN_NUM = re.compile(r"\b(20\d{12})\b")


def extract_ttn(text: str = "", attachments: list | None = None) -> str | None:
    blob = text or ""
    for a in attachments or []:
        if isinstance(a, dict):
            blob += " " + " ".join(
                str(a.get(k) or "")
                for k in ("url", "title", "name", "payload", "subtitle")
            )
    hit = _TTN_NUM.search(blob)
    return hit.group(1) if hit else None


def is_shipment_message(text: str, attachments: list | None = None) -> bool:
    """Менеджер / НП: ТТН, трекінг, картка відправки."""
    blob = (text or "").strip()
    if _SHIPMENT.search(blob) or extract_ttn(blob, attachments):
        return True
    for a in attachments or []:
        if not isinstance(a, dict):
            continue
        bits = " ".join(
            str(a.get(k) or "")
            for k in ("url", "title", "name", "payload", "subtitle")
        )
        if _SHIPMENT.search(bits) or _TTN_NUM.search(bits):
            return True
        if a.get("type") == "interactive":
            for b in (a.get("buttons") or []):
                title = str((b or {}).get("title") or "")
                url = str((b or {}).get("url") or "")
                if "відстеж" in title.lower() or "novaposhta" in url.lower() or _SHIPMENT.search(url):
                    return True
    return False


def mark_shipment_handled(conv_id: int, *, text: str = "", ttn: str | None = None) -> dict:
    """Чернетка: реальна відправка/ТТН — бот лише по статусу, без нового продажу."""
    draft = db.get_draft(conv_id)
    found = (ttn or "").strip() or extract_ttn(text or "")
    if not found:
        for msg in reversed(db.list_messages(conv_id, limit=8)):
            if msg.get("direction") != "out":
                continue
            found = extract_ttn(msg.get("text") or "", msg.get("attachments") or [])
            if found:
                break
    # Без ТТН не ставимо «відправлено» — інакше «вибачте, це бот» глушив діалог
    if not found and not is_shipment_message(text or ""):
        return draft
    draft["ttn_notified"] = True
    draft["shipment_by_manager"] = True
    draft["order_thanks_sent"] = True
    if found:
        draft["ttn"] = found[:32]
    return db.save_draft(conv_id, draft)


def recent_shipment_outbound(messages: list[dict], *, limit: int = 12) -> bool:
    """Лише реальний ТТН/трекінг у недавніх out — не шаблон «дякуємо за замовлення»."""
    for m in reversed(messages[-limit:]):
        if m.get("direction") != "out":
            continue
        sender = m.get("sender") or ""
        if sender not in ("page", "operator", "bot"):
            continue
        text = m.get("text") or ""
        atts = m.get("attachments") or []
        if extract_ttn(text, atts):
            return True
        if is_shipment_message(text, atts) and sender in ("page", "operator"):
            return True
    return False


def order_fulfilled(draft: dict | None) -> bool:
    """Замовлення закрите лише якщо є ТТН або явна відправка менеджера з прапорцем+ТТН."""
    d = draft or {}
    if d.get("ttn"):
        return True
    if d.get("ttn_notified") and d.get("shipment_by_manager"):
        return True
    if d.get("order_thanks_sent") and d.get("payment_notified") and d.get("ttn_notified"):
        return True
    return False


def clear_shipment_lock(conv_id: int) -> dict:
    """Новий інтерес / продаж — зняти блокування «вже відправлено»."""
    draft = db.get_draft(conv_id)
    for key in (
        "ttn_notified",
        "shipment_by_manager",
        "order_thanks_sent",
        "ttn",
        "out_of_range_notified",
    ):
        draft.pop(key, None)
    return db.save_draft(conv_id, draft)


def sale_in_progress(history: list[dict] | None = None, draft: dict | None = None) -> bool:
    """У чаті ще підбір/розмір — не відповідати шаблоном «вже відправлено»."""
    d = draft or {}
    if d.get("interest_product_id") or d.get("items") or d.get("fit_size"):
        if not d.get("ttn"):
            return True
    if recently_asked_measurements(history or [], limit=6):
        return True
    return False


def is_live_manager_echo(text: str) -> bool:
    """Ручний менеджер / відділ продажів — бот має замовкнути (mode=human)."""
    t = (text or "").strip()
    if not t:
        return False
    if is_shipment_message(t):
        return True
    from . import draft_ops
    if draft_ops.is_manager_order_lock(t):
        return True
    if _MANAGER_MARKER.search(t):
        return True
    return False


def is_automated_page_echo(text: str) -> bool:
    """Echo від Meta Ads / FAQ / commerce — не ручний менеджер.

    Звичайне «напишіть зріст і вагу» без маркерів реклами = менеджер у Inbox.
    Інакше бот не скасовував debounce і дублював відповідь.
    """
    t = (text or "").strip()
    if not t:
        return False
    # Спочатку менеджер / продажі — ніколи не вважати авто-FAQ
    if is_live_manager_echo(t):
        return False
    low = t.lower()
    # Лише явні шаблони Meta Ads / commerce — не будь-яке «напишіть зріст»
    # (менеджер часто пише те саме; mid-echo бота вже відсікає attach_echo)
    if _META_AUTO.search(low):
        return True
    if "діє знижка" in low and "зріст" in low:
        return True
    if "новинка" in low and ("зріст" in low or "бренд" in low):
        return True
    if "replied to an ad" in low or "этот чат создан facebook" in low:
        return True
    # Commerce / pay від Meta
    if _ASKS_PAY.search(low) and ("замовлен" in low or "обирайте" in low or "оберіть" in low):
        return True
    return False


def manager_has_last_word(messages: list[dict]) -> bool:
    """Останнє вихідне — жива людина в Inbox, не картка товару і не авто-FAQ."""
    for m in reversed(messages or []):
        if m.get("direction") != "out":
            continue
        sender = m.get("sender") or ""
        if sender == "bot":
            return False
        if sender in ("page", "operator"):
            body = m.get("text") or ""
            if is_automated_page_echo(body):
                return False
            return is_live_manager_echo(body)
        return False
    return False


def page_or_manager_replied_after_inbound(messages: list[dict], *, within_sec: int = 600) -> bool:
    """Менеджер/сторінка вже відповіли після останнього inbound — бот мовчить."""
    last_in_ts = 0
    for m in reversed(messages):
        if m.get("direction") == "in":
            last_in_ts = int(m.get("created_at") or 0)
            break
    if not last_in_ts:
        return False
    now_ts = time.time()
    for m in reversed(messages):
        if m.get("direction") != "out":
            continue
        sender = m.get("sender") or ""
        if sender not in ("page", "operator"):
            continue
        ts = int(m.get("created_at") or 0)
        if ts < last_in_ts:
            break
        body = m.get("text") or ""
        # Ручний менеджер / продажі — довше тримаємо тишу
        window = 3600 if is_live_manager_echo(body) else within_sec
        if now_ts - ts > window and ts - last_in_ts > window:
            continue
        # Meta Ads FAQ — теж «хтось уже відповів», бот не дублює size/pay CTA
        return True
    return False


_OOR_OUT = re.compile(
    r"немає\s+вашого\s+розміру|максимум\s*4\s*x?l|максимальн\w*\s*4|"
    r"можуть\s+бути\s+замал|розмір\w*\s*5\s*[-–/]?\s*6|поки\s+немає.{0,20}[5-7]\s*x",
    re.I,
)


def history_said_out_of_range(messages: list[dict] | None, *, limit: int = 16) -> bool:
    """Менеджер/бот уже сказали, що розміру немає — не продавати знову зі стікера."""
    for m in (messages or [])[-limit:]:
        if m.get("direction") != "out":
            continue
        if _OOR_OUT.search(m.get("text") or ""):
            return True
    return False


def recently_asked_measurements(messages: list[dict], *, limit: int = 16) -> bool:
    """Чи вже просили зріст/вагу (бот або авто-FAQ сторінки)."""
    for m in messages[-limit:]:
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "")
        if _ASKS_MEASURES.search(body) or ("зріст" in body.lower() and "ваг" in body.lower()):
            return True
    return False


def draft_has_measures(draft: dict | None) -> bool:
    d = draft or {}
    if d.get("fit_size") or d.get("out_of_range_notified"):
        return True
    if d.get("height_cm") and d.get("weight_kg"):
        return True
    if d.get("ua_size") or d.get("waist_cm"):
        return True
    return False


def sync_ask_flags_from_history(conv_id: int, history: list[dict] | None = None) -> dict:
    """Підтягнути meta_asked_size/pay з уже надісланих out (антидубль між ходами)."""
    draft = db.get_draft(conv_id)
    history = history if history is not None else db.list_messages(conv_id, limit=24)
    changed = False
    if not draft.get("meta_asked_size") and recently_asked_measurements(history):
        draft["meta_asked_size"] = True
        changed = True
    if not draft.get("meta_asked_pay") and recently_offered_pay(history):
        draft["meta_asked_pay"] = True
        changed = True
    if changed:
        db.save_draft(conv_id, draft)
    return draft


def should_ask_measurements(conv_id: int, draft: dict | None = None) -> bool:
    """False = вже питали / уже є параметри — не спамити «зріст і вагу»."""
    history = db.list_messages(conv_id, limit=24)
    d = sync_ask_flags_from_history(conv_id, history) if draft is None else draft
    if draft is not None and not d.get("meta_asked_size") and recently_asked_measurements(history):
        d = dict(d)
        d["meta_asked_size"] = True
    if draft_has_measures(d) or d.get("meta_asked_size"):
        return False
    if recently_asked_measurements(history):
        return False
    return True


def mark_size_asked(conv_id: int) -> None:
    draft = db.get_draft(conv_id)
    if draft.get("meta_asked_size"):
        return
    draft["meta_asked_size"] = True
    db.save_draft(conv_id, draft)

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
        # Той самий текст майже слово-в-слово за останні 30 хв
        return recently_sent_similar(conv_id, text, within_sec=1800)
    # Прохання замірів — не повторювати годинами (інакше Meta Ads + icebreaker = спам)
    window = 24 * 3600 if kind == "size_ask" else within_sec
    if kind == "followup":
        window = 12 * 3600
    history = db.list_messages(conv_id, limit=24)
    now_ts = time.time()
    for m in reversed(history):
        if m.get("direction") != "out":
            continue
        age = now_ts - int(m.get("created_at") or 0)
        if age > window:
            break
        if cta_kind(m.get("text") or "") == kind:
            return True
        if kind == "pay_choice":
            for a in m.get("attachments") or []:
                if not isinstance(a, dict):
                    continue
                for b in (a.get("buttons") or []):
                    if str(b.get("payload") or "") in ("PAY_FULL", "PAY_COD"):
                        return True
    if recently_sent_similar(conv_id, text, within_sec=min(window, 3600)):
        return True
    return False


def recently_sent_similar(conv_id: int, text: str, *, within_sec: int = 1800) -> bool:
    """Не дублювати майже ідентичну репліку (спам icebreaker / шаблонів)."""
    needle = re.sub(r"\s+", " ", (text or "").strip().lower())
    if len(needle) < 12:
        return False
    # Порівнюємо ядро без емодзі
    core = re.sub(r"[^\w\sа-яіїєґ]", "", needle, flags=re.I)[:120]
    now_ts = time.time()
    for m in reversed(db.list_messages(conv_id, limit=16)):
        if m.get("direction") != "out":
            continue
        age = now_ts - int(m.get("created_at") or 0)
        if age > within_sec:
            break
        prev = re.sub(r"\s+", " ", (m.get("text") or "").strip().lower())
        prev_core = re.sub(r"[^\w\sа-яіїєґ]", "", prev, flags=re.I)[:120]
        if not prev_core:
            continue
        if core == prev_core or core in prev_core or prev_core in core:
            return True
    return False


def absorb_page_echo(conv_id: int, text: str) -> dict:
    """З echo Meta витягнути модель / прапорці в чернетку.

    Нова реклама з іменованою моделлю (WOLFHART тощо) або сильніший SKU
    має перебити застарілий інтерес (кепка / порожній soft score).
    """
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

    force_product = is_live_manager_echo(t)
    pick = None
    m = _PRODUCT_FROM_AUTO.search(t)
    try:
        from . import draft_ops, inventory

        # Повний текст реклами: «ALPHA Softshell» ≠ токен «ALPHA», «зимова куртка» ≠ Softshell
        pick = draft_ops._resolve_from_page_echo(t)
        if not pick and m:
            keys = inventory.detected_model_keys(t)
            token = keys[0] if keys else m.group(0)
            found = inventory.resolve_products(token, limit=5)
            rows = found.get("products") or []
            pick = inventory.pick_best_product(t, rows) if rows else None
            if not pick and rows:
                pick = inventory.pick_best_product(token, rows) or rows[0]
        elif not pick and (is_automated_page_echo(t) or draft.get("meta_asked_size")):
            pick = draft_ops._resolve_from_page_echo(t)

        cur_name = draft_ops._draft_product_label(draft)
        from_ad = bool(is_automated_page_echo(t) or _META_AUTO.search(t))
        if pick and draft_ops.should_upgrade_interest(
            cur_name, pick, force=force_product, from_ad=from_ad
        ):
            draft = draft_ops.apply_product_pick(draft, pick, size=draft.get("fit_size"))
            changed = True
        elif m and force_product and not pick:
            token = m.group(0)
            draft["interest_product_name"] = token.upper() if token.isascii() else token
            changed = True
    except Exception:
        # Фоллбек: стара поведінка лише для порожньої чернетки
        if m and (force_product or not draft.get("interest_product_id")):
            token = m.group(0)
            draft["interest_product_name"] = token.upper() if token.isascii() else token
            try:
                from . import inventory
                found = inventory.resolve_products(token, limit=5)
                rows = found.get("products") or []
                pick = inventory.pick_best_product(token, rows) if rows else None
                if pick:
                    draft["interest_product_id"] = pick.get("product_id")
                    draft["interest_product_name"] = pick.get("name") or draft["interest_product_name"]
            except Exception:
                pass
            changed = True

    if changed:
        db.save_draft(conv_id, draft)
    return draft
