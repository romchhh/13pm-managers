"""Бот-асистент: тиша менеджера → mode=bot, подяка за дані НП, follow-up 30 хв."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from . import db, handoff, shop, sizing, style

log = logging.getLogger("assist")

# Клієнт написав, менеджер мовчить 1 хв → бот відповідає і mode=bot
MANAGER_SILENT_SEC = 60
# Менеджер/бот написав, клієнт мовчить → м'яке нагадування
CLIENT_SILENT_FOLLOWUP_SEC = 30 * 60
FOLLOWUP_COOLDOWN_SEC = 10 * 3600
ASSIST_LOOKBACK_SEC = 36 * 3600
ASSIST_POLL_SEC = 15  # бекап-цикл (основний таймер — точний sleep)
BOT_UNANSWERED_SEC = 25
BOT_UNANSWERED_LOOKBACK_SEC = 10 * 3600
_PASSIVE_UNANSWERED = re.compile(
    r"^(?:\[вкладення\]|клієнт надіслав фото.*|❤️|♥️|👍|🙏|👌|\.+)\s*$",
    re.I,
)

_PHONE = re.compile(r"(?:\+?380|80|0)\d{9}\b|\b\d{10,12}\b")
_NP = re.compile(
    r"відділен|отделен|нов(а|ої|ую)?\s*пошт|н\.?\s*п\.?|пошта|отд\.|warehouse|np\b|"
    r"№\s*\d{1,4}\b|отделение",
    re.I,
)
_CITY = re.compile(
    r"місто|город|київ|львів|харків|одес|дніпр|запоріж|вінниц|полтав|черкас|"
    r"микола|хмельниц|рівн|терноп|луцьк|івано|чернів|ужгород|крив|небесн|вул\.|просп",
    re.I,
)
_NUMBERED = re.compile(r"(?:^|\n)\s*[1-4][.)]\s*\S", re.M)
# Лише пробіл/таб між словами — не перенос (інакше «Копия\nДопоможіть» = «ПІБ»)
_FIO = re.compile(
    r"\b[А-ЯІЇЄҐA-Z][а-яіїєґa-z'’-]{1,30}[ \t]+[А-ЯІЇЄҐA-Z][а-яіїєґa-z'’-]{1,30}"
    r"(?:[ \t]+[А-ЯІЇЄҐA-Z][а-яіїєґa-z'’-]{1,30})?\b"
)
_FIO_STOP = re.compile(
    r"^(допомож|підібр|напиш|хочу|замов|куртк|штан|худі|кофт|розмір|ваг|зріст|"
    r"трафик|трафік|копия|копія|copy|wolfhart|bravo|alpha|delta|змінити|так)",
    re.I,
)
_AD_TRAFFIC = re.compile(
    r"трафик|трафік|\bfb\b|копия|копія|copy\b|\d{1,2}\.\d{2}\s+\d{1,2}\s*[-–]\s*\d{2}",
    re.I,
)

# Точний таймер на чат + захист від подвійної відповіді
_due_at: dict[int, float] = {}
_tasks: dict[int, asyncio.Task] = {}
_inflight: set[int] = set()
_assisted_mid: dict[int, str] = {}  # conv_id → mid останнього inbound, на який вже відповіли


def is_night(moment=None) -> bool:
    return not handoff.on_shift(moment)


def _recently_asked_delivery(history: list[dict] | None) -> bool:
    if not history:
        return False
    for m in history[-8:]:
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "").lower()
        if ("телефон" in body or "піб" in body or "отримувач" in body) and (
            "відділен" in body or "місто" in body or "пошт" in body
        ):
            return True
        if "надішл" in body and ("дані" in body or "відділен" in body):
            return True
        # Після помилки оплати: «уточніть місто і номер відділення»
        if (
            ("уточн" in body or "напиш" in body)
            and ("місто" in body or "відділен" in body)
            and ("пошт" in body or "оплат" in body or "оформлен" in body)
        ):
            return True
    return False


def extract_phone(text: str) -> str | None:
    """UA-телефон з рядків повідомлення; ігнорує рекламні ярлики / зліплені дати."""
    t = text or ""
    if not t:
        return None
    # Цілий блок — реклама без окремого валідного рядка з тел.
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()] or [t.strip()]
    for ln in lines:
        if _AD_TRAFFIC.search(ln):
            continue
        m = _PHONE.search(ln)
        if not m:
            continue
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        if digits.startswith("380") and len(digits) >= 12:
            return digits[:12]
        if digits.startswith("80") and len(digits) >= 11:
            return "3" + digits[:11]
        if digits.startswith("0") and len(digits) >= 10:
            return "38" + digits[:10]
        norm = shop.normalize_phone(ln)
        if len(norm) == 12 and norm.startswith("380"):
            return norm
        if len(norm) == 10 and norm.startswith("0"):
            return "38" + norm
    # Фоллбек: увесь текст лише якщо це не реклама
    if _AD_TRAFFIC.search(t):
        return None
    if not _PHONE.search(t):
        return None
    digits = shop.normalize_phone(t)
    if len(digits) == 12 and digits.startswith("380"):
        return digits
    if len(digits) == 10 and digits.startswith("0"):
        return "38" + digits
    return None


def _looks_like_phone(text: str) -> bool:
    """Справжній UA-телефон, не «зліплені» дати з рекламного ярлика 26.10 30-45."""
    return bool(extract_phone(text))


def _looks_like_fio(text: str) -> bool:
    m = _FIO.search(text or "")
    if not m:
        return False
    parts = m.group(0).split()
    if any(_FIO_STOP.search(p) for p in parts):
        return False
    return True


def is_bad_recipient_name(name: str | None) -> bool:
    """Фейкові імена з рекламних ярликів / кнопок («Копия Допоможіть»)."""
    n = (name or "").strip()
    if not n or len(n) < 3:
        return True
    if _AD_TRAFFIC.search(n):
        return True
    parts = re.split(r"[\s\n]+", n)
    if any(_FIO_STOP.search(p) for p in parts if p):
        return True
    # одне слово без прізвища — слабкий отримувач
    if len([p for p in parts if p]) < 2:
        return True
    return False


def extract_recipient_name(text: str) -> str | None:
    """Найкращий ПІБ з повідомлення з контактами."""
    t = text or ""
    if _looks_like_fio(t):
        m = _FIO.search(t)
        if m and not is_bad_recipient_name(m.group(0)):
            return re.sub(r"\s+", " ", m.group(0)).strip()[:120]
    for ln in (ln.strip() for ln in t.splitlines() if ln.strip()):
        if _PHONE.search(ln) or _NP.search(ln) or re.fullmatch(r"[\d\s+\-()]+", ln):
            continue
        if _AD_TRAFFIC.search(ln) or is_bad_recipient_name(ln):
            continue
        if _CITY.search(ln) and len(ln.split()) <= 3 and not _FIO.search(ln):
            continue  # «м.Рівне» — не ПІБ
        if len(ln.split()) >= 2 and len(ln) <= 80 and not re.search(r"https?://", ln):
            if _looks_like_fio(ln) or (ln[0].isupper() and not _FIO_STOP.search(ln.split()[0])):
                return ln[:120]
    return None


def looks_like_order_details(text: str, history: list[dict] | None = None) -> bool:
    """Клієнт скинув дані для відправки: ПІБ / телефон / місто / відділення."""
    t = (text or "").strip()
    if not t or len(t) < 6:
        return False
    # Рекламний ярлик / підбір розміру — це НЕ контакти
    if _AD_TRAFFIC.search(t):
        return False
    low = t.lower()
    if re.search(r"підібр\w*\s+розмір|як\s+підібрати\s+розмір|чи\s+є\s+мій\s+розмір", low):
        return False
    if re.search(r"хочу\s+замовити|зріст|ваг[ау]", low) and not _looks_like_phone(t):
        # «Хочу замовити» / заміри без телефону — не оформлення
        if not (_NP.search(t) and _looks_like_fio(t)):
            return False
    phone = _looks_like_phone(t)
    np_hit = bool(_NP.search(t))
    city_hit = bool(_CITY.search(t))
    numbered = len(_NUMBERED.findall(t)) >= 2
    fio = _looks_like_fio(t)
    # Повний блок даних
    if phone and (np_hit or city_hit or numbered or fio):
        return True
    if numbered and (phone or np_hit or city_hit):
        return True
    if fio and phone and len(t) >= 20:
        return True
    # Відповідь лише відділенням після запиту менеджера/бота
    if (np_hit or city_hit) and re.search(r"\d", t) and _recently_asked_delivery(history):
        return True
    return False


def order_thanks_text() -> str:
    return style.PHRASES.get("order_thanks") or (
        "Дякуємо за ваше замовлення ✅\n"
        "Вже готуємо до відправки.\n"
        "Номер накладної надішлемо, щойно зʼявиться — також продублюємо сюди 📦"
    )


def _last_out(messages: list[dict]) -> dict | None:
    for m in reversed(messages):
        if m.get("direction") == "out":
            return m
    return None


def _last_in(messages: list[dict]) -> dict | None:
    for m in reversed(messages):
        if m.get("direction") == "in":
            return m
    return None


def _last_operator_out(messages: list[dict]) -> dict | None:
    for m in reversed(messages):
        if m.get("direction") == "out" and (m.get("sender") or "") in ("operator", "page"):
            # page automation FAQ — не вважаємо «менеджер відповів»
            from . import automation
            if (m.get("sender") or "") == "page" and automation.is_automated_page_echo(m.get("text") or ""):
                continue
            return m
    return None


def _bot_replied_after(history: list[dict], in_ts: int) -> bool:
    for m in history:
        if (
            m.get("direction") == "out"
            and (m.get("sender") or "") == "bot"
            and int(m.get("created_at") or 0) >= in_ts
        ):
            return True
    return False


def _inbound_preview(msg: dict | None) -> str:
    if not msg:
        return ""
    text = (msg.get("text") or "").strip()
    if text:
        return text
    atts = msg.get("attachments") or []
    for a in atts:
        name = (a.get("name") or a.get("title") or "").strip()
        if name:
            return name
    if atts:
        return "клієнт надіслав фото/вкладення"
    return ""


def unanswered_client_text(history: list[dict], *, max_msgs: int = 4) -> str:
    """Склеює останні вхідні без відповіді менеджера/бота — контекст для takeover."""
    last_op = _last_operator_out(history)
    op_ts = int(last_op.get("created_at") or 0) if last_op else 0
    # також не брати повідомлення, на які бот уже відповів
    last_bot_ts = 0
    for m in reversed(history):
        if m.get("direction") == "out" and (m.get("sender") or "") == "bot":
            last_bot_ts = int(m.get("created_at") or 0)
            break
    floor = max(op_ts, last_bot_ts)
    chunk: list[str] = []
    for m in reversed(history):
        if m.get("direction") != "in":
            continue
        if int(m.get("created_at") or 0) <= floor:
            break
        preview = _inbound_preview(m)
        if preview:
            chunk.append(preview)
        if len(chunk) >= max_msgs:
            break
    if not chunk:
        return _inbound_preview(_last_in(history))
    chunk.reverse()
    # унікальні підряд
    merged: list[str] = []
    for t in chunk:
        if not merged or merged[-1] != t:
            merged.append(t)
    return "\n".join(merged)[:1200]


def manager_still_silent(history: list[dict]) -> tuple[bool, dict | None]:
    """Чи є невідповідене вхідне від клієнта."""
    last_in = _last_in(history)
    if not last_in:
        return False, None
    in_ts = int(last_in.get("created_at") or 0)
    last_op = _last_operator_out(history)
    if last_op and int(last_op.get("created_at") or 0) >= in_ts:
        return False, last_in
    if _bot_replied_after(history, in_ts):
        return False, last_in
    return True, last_in


def shipment_owned_by_manager(conv_id: int, history: list[dict] | None = None, draft: dict | None = None) -> bool:
    """Чи вже була відправка/ТТН (менеджер або бот) — для контексту, не для глушіння бота."""
    from . import automation

    draft = draft if draft is not None else db.get_draft(conv_id)
    if automation.order_fulfilled(draft):
        return True
    history = history if history is not None else db.list_messages(conv_id, limit=20)
    return automation.recent_shipment_outbound(history)


def should_assist_now(conv: dict, text: str, history: list[dict] | None = None) -> bool:
    """Чи бот має відповісти прямо зараз (навіть якщо mode=human).

    Дані замовлення / заміри — одразу. Інше в human — після MANAGER_SILENT_SEC.
    Після ТТН / «замовлення прийняли» менеджера — не перехоплювати чат.
    """
    from . import automation

    history = history if history is not None else db.list_messages(conv["id"], limit=30)
    text = (text or "").strip()
    atts_only = (not text) and bool(_last_in(history) and (_last_in(history) or {}).get("attachments"))

    # Менеджер уже закрив замовлення в Meta — лишаємось у human
    if shipment_owned_by_manager(conv["id"], history):
        return False

    # Менеджер уже в треді — «+», вибачення і відмова від ціни не перехоплюємо
    from . import humanize
    if automation.manager_has_last_word(history) and humanize.inbound_situation(text) in (
        "soft_ack", "parcel_hold", "price_decline", "later", "waitlist",
    ):
        return False

    # База: дані замовлення / заміри — завжди можна відповісти (і вночі теж)
    if text and looks_like_order_details(text, history):
        return True
    if text and sizing.parse_measurements(text).get("complete"):
        return True

    mode = (conv.get("mode") or "bot")
    if mode == "bot":
        return bool(text) or atts_only

    silent, last_in = manager_still_silent(history)
    if not silent or not last_in:
        return False
    age = time.time() - int(last_in.get("created_at") or time.time())
    return age >= MANAGER_SILENT_SEC

def takeover_to_bot(conv_id: int) -> dict:
    """Перемикає чат у режим бота після тиші менеджера."""
    cancel_timer(conv_id)
    db.set_mode(conv_id, "bot")
    return db.get_conversation(conv_id) or {"id": conv_id, "mode": "bot"}


def try_order_details_reply(conv: dict, text: str, history: list[dict] | None = None) -> dict | None:
    """Миттєва відповідь на дані доставки без LLM."""
    history = history if history is not None else db.list_messages(conv["id"], limit=20)
    if not looks_like_order_details(text, history):
        return None
    from . import draft_ops, retail

    # Підбір розміру / старт замовлення без контактів — не цей хендлер
    intent = retail.classify_intent(text or "")
    if intent in ("size_help", "stock_ask", "greeting"):
        return None

    # Єдине самовідновлення: товар / розмір / контакти
    draft = db.get_draft(conv["id"])
    draft["delivery_raw"] = (text or "")[:500]
    # Нові дані доставки — скинути сміттєві ref, щоб оплата пересобрала НП
    if len(str(draft.get("city_ref") or "")) < 8:
        draft.pop("city_ref", None)
        draft.pop("city_name", None)
    if len(str(draft.get("warehouse_ref") or "")) < 8:
        draft.pop("warehouse_ref", None)
        draft.pop("warehouse_name", None)
    # Якщо клієнт явно дав місто/відділення — оновити raw і дозволити resolve
    if re.search(r"відділен|отделен|м\.?\s*[А-ЯІЇЄҐA-Z]", text or "", re.I):
        draft.pop("city_ref", None)
        draft.pop("warehouse_ref", None)
    phone = extract_phone(text or "")
    if phone:
        draft["phone"] = phone
    extracted = extract_recipient_name(text or "")
    if extracted:
        draft["name"] = extracted
    draft = draft_ops.reconcile_draft(draft, history, inbound_text=text)
    if draft.get("order_thanks_sent") or draft.get("ttn_notified"):
        return {
            "handled": True,
            "already": True,
            "say": "Дані вже прийняли раніше — не дублюй «дякуємо», коротко підтверди що все ок.",
        }

    # Без товару в чернетці — не питай CAT_*, якщо в тексті/історії вже є модель
    if not (draft.get("items") or []):
        db.save_draft(conv["id"], draft)
        if draft.get("interest_product_name"):
            if not draft.get("fit_size"):
                return {
                    "handled": True,
                    "send": (
                        f"Бачу {draft['interest_product_name']}👌 "
                        "Напишіть зріст і вагу — підберу розмір і оформлю."
                    ),
                    "kind": "order_need_size",
                }
            return {
                "handled": True,
                "send": (
                    f"Дані прийняв 👍 Оформлюємо {draft['interest_product_name']}"
                    + (f", розмір {draft['fit_size']}" if draft.get("fit_size") else "")
                    + "? Напишіть «так» або уточніть модель."
                ),
                "kind": "order_confirm_product",
            }
        # Немає ні товару, ні явного телефону — краще не відповідати цим шаблоном
        if not draft.get("phone"):
            return None
        return {
            "handled": True,
            "send": style.PHRASES.get("order_need_product") or (
                "Дані прийняв 👍 Підкажіть ще, яку модель оформлюємо — штани, куртку чи худі/кофту?"
            ),
            "kind": "order_need_product",
            "quick_replies": style.PRODUCT_QUICK,
        }

    # Контакти є — спочатку підтвердження (Так/Змінити), потім оплата
    if not draft.get("payment_notified") and not draft.get("payment_status"):
        from . import automation, retail
        db.save_draft(conv["id"], draft)
        # Уже підтвердили / Meta питала оплату / уточнили відділення після recap → одразу оплата
        if (
            draft.get("order_confirmed")
            or draft.get("meta_asked_pay")
            or automation.recently_offered_pay(history)
        ):
            draft["order_confirmed"] = True
            db.save_draft(conv["id"], draft)
            return {
                "handled": True,
                "send": (
                    "Дякуємо, дані по доставці прийняли ✅\n"
                    + (style.PHRASES.get("pay_choose") or "Оберіть спосіб оплати 👌")
                ),
                "kind": "pay_already",
                "buttons": [
                    {"type": "postback", "title": "Онлайн оплата", "payload": "PAY_FULL"},
                    {"type": "postback", "title": "Післяплата", "payload": "PAY_COD"},
                ],
            }
        draft["order_confirmed"] = False
        db.save_draft(conv["id"], draft)
        return {
            "handled": True,
            "send": retail.order_recap(draft, history),
            "kind": "order_confirm",
            "quick_replies": [
                {"title": "Так ✅", "payload": "ORDER_CONFIRM_YES"},
                {"title": "Змінити", "payload": "ORDER_CONFIRM_EDIT"},
            ],
        }

    draft["order_thanks_sent"] = True
    draft["order_thanks_at"] = int(time.time())
    db.save_draft(conv["id"], draft)
    return {"handled": True, "send": order_thanks_text(), "kind": "order_thanks"}


# Вже чекаємо відповідь клієнта — повторне «актуально ще?» зайве і часто валить Meta API
_WAITING_CTA = re.compile(
    r"бажаєте замовити|хочете замовити|можемо оформити|оформити відправк|"
    r"напишіть(?:\s+будь ласка)?\s+(?:піб|п\.?\s*і\.?\s*б|телефон|зріст)|"
    r"(?:вкажіть|напишіть).{0,40}зріст|"
    r"актуально ще|сьогодні відправили|підбер(у|емо)|яку модель|"
    r"штани,\s*куртку|що саме цікавить|що дивимось|"
    r"показати\s+(?:2\s+)?варіант|до комплекту",
    re.I,
)
_NO_FOLLOWUP_OUT = re.compile(
    r"актуально ще|я на зв|немає в наявності|немає підходящ|"
    r"може бути малий|максимум\s*4\s*xl|з[ʼ']являться більші|"
    r"передати менеджеру|напишемо вам|чекаю ваш|"
    r"зріст.{0,50}ваг|ваг.{0,50}зріст",
    re.I,
)


def needs_client_followup(conv: dict, history: list[dict] | None = None) -> bool:
    # Follow-up лише коли чат веде бот — не турбуємо human-діалог
    if (conv.get("mode") or "bot") != "bot":
        return False
    # Лише у відкритому 24h RESPONSE-вікні (без HUMAN_AGENT / без closed)
    from . import meta as meta_api
    if meta_api.window_status(conv.get("last_user_message_at")) != "open":
        return False
    history = history if history is not None else db.list_messages(conv["id"], limit=40)
    last_out = _last_out(history)
    last_in = _last_in(history)
    if not last_out:
        return False
    # Не пінгувати після фейлу Meta — і не плодити «Не надіслано»
    if (last_out.get("status") or "") == "failed":
        return False
    if (last_out.get("sender") or "") != "bot":
        return False
    out_ts = int(last_out.get("created_at") or 0)
    if time.time() - out_ts < CLIENT_SILENT_FOLLOWUP_SEC:
        return False
    if time.time() - out_ts > ASSIST_LOOKBACK_SEC:
        return False
    if last_in and int(last_in.get("created_at") or 0) > out_ts:
        return False
    draft = db.get_draft(conv["id"])
    last_fu = int(draft.get("followup_sent_at") or 0)
    if last_fu and time.time() - last_fu < FOLLOWUP_COOLDOWN_SEC:
        return False
    # Не чіпати просто browse / FAQ — лише коли вже був інтерес до товару/замовлення
    from . import retail
    if not retail.should_followup(draft):
        return False
    out_text = (last_out.get("text") or "").strip()
    low = out_text.lower()
    if "дякуємо за ваше замовлення" in low or "накладної" in low or "без проблем" in low:
        return False
    if "якщо щось знадобиться" in low:
        return False
    if draft.get("order_thanks_sent") and not draft.get("payment_url"):
        return False
    if (
        draft.get("out_of_range_notified")
        or draft.get("stock_ok") is False
        or draft.get("pause_sales")
        or draft.get("do_not_contact")
        or draft.get("hostile_muted")
        or draft.get("needs_np_manual")
    ):
        return False
    # Уже є ПІБ + телефон + відділення — не просити те саме знову
    if (
        draft.get("phone")
        and draft.get("name")
        and not is_bad_recipient_name(draft.get("name"))
        and (draft.get("delivery_raw") or draft.get("city_ref"))
    ):
        return False
    # Не пінгувати одразу після ескалації / «менеджер звʼяжеться» / «розміру немає»
    if "менеджер" in low and ("звʼяже" in low or "зв'яже" in low or "передав" in low or "сповіст" in low):
        return False
    if _NO_FOLLOWUP_OUT.search(out_text):
        return False
    # Вже питали follow-up / «актуально» у цьому чаті — не повторювати
    for m in history[-12:]:
        if m.get("direction") != "out":
            continue
        low_m = (m.get("text") or "").lower()
        if "актуально" in low_m or "якщо зручно" in low_m and "відділення" in low_m:
            return False
    # Вже є чіткий CTA / питання («Бажаєте замовити?») — другий пінг не потрібен
    if _WAITING_CTA.search(out_text) or out_text.rstrip().endswith("?"):
        return False
    # Чекаємо заміри — не спамити
    if "зріст" in low and "ваг" in low:
        return False
    return True


def mark_followup_sent(conv_id: int) -> None:
    draft = db.get_draft(conv_id)
    draft["followup_sent_at"] = int(time.time())
    db.save_draft(conv_id, draft)


def mark_followup_blocked(conv_id: int, reason: str = "") -> None:
    """Meta відхилила проактивний пінг — більше не пробуємо в цьому вікні."""
    draft = db.get_draft(conv_id)
    draft["followup_sent_at"] = int(time.time())
    draft["followup_blocked"] = (reason or "send_failed")[:300]
    db.save_draft(conv_id, draft)


def followup_text() -> str:
    return style.PHRASES.get("followup") or (
        "Якщо зручно — напишіть ПІБ, телефон і відділення НП, оформлю відправку 👌"
    )


def cancel_timer(conv_id: int) -> None:
    _due_at.pop(conv_id, None)
    task = _tasks.pop(conv_id, None)
    if task and not task.done():
        task.cancel()


def claim(conv_id: int) -> bool:
    if conv_id in _inflight:
        return False
    _inflight.add(conv_id)
    return True


def release(conv_id: int) -> None:
    _inflight.discard(conv_id)


def mark_assisted(conv_id: int, inbound_mid: str | None) -> None:
    if inbound_mid:
        _assisted_mid[conv_id] = inbound_mid


def already_assisted(conv_id: int, inbound_mid: str | None) -> bool:
    if not inbound_mid:
        return False
    return _assisted_mid.get(conv_id) == inbound_mid


def evaluate_takeover(conv_id: int) -> dict[str, Any] | None:
    """Перевірка перед takeover: mode=human, тиша ≥1хв, є текст/вкладення."""
    conv = db.get_conversation(conv_id)
    if not conv or (conv.get("mode") or "bot") != "human":
        return None
    history = db.list_messages(conv_id, limit=30)
    if shipment_owned_by_manager(conv_id, history):
        return None
    silent, last_in = manager_still_silent(history)
    if not silent or not last_in:
        return None
    in_ts = int(last_in.get("created_at") or 0)
    if time.time() - in_ts < MANAGER_SILENT_SEC:
        return None
    mid = last_in.get("mid")
    if already_assisted(conv_id, mid):
        return None
    text = unanswered_client_text(history)
    if not text:
        return None
    return {
        "conv": conv,
        "text": text,
        "inbound_ts": in_ts,
        "inbound_mid": mid,
    }


def schedule_human_assist(conv_id: int, runner) -> None:
    """Ставить/зсуває точний таймер на MANAGER_SILENT_SEC після inbound у human."""
    due = time.time() + MANAGER_SILENT_SEC
    _due_at[conv_id] = due
    old = _tasks.get(conv_id)
    if old and not old.done():
        old.cancel()

    async def _wait():
        try:
            while True:
                target = _due_at.get(conv_id)
                if target is None:
                    return
                delay = target - time.time()
                if delay > 0:
                    await asyncio.sleep(delay + 0.3)
                    continue
                hit = evaluate_takeover(conv_id)
                if not hit:
                    _due_at.pop(conv_id, None)
                    return
                await runner(hit)
                return
        except asyncio.CancelledError:
            return
        except Exception:
            log.exception("delayed assist conv=%s", conv_id)
        finally:
            _tasks.pop(conv_id, None)

    _tasks[conv_id] = asyncio.create_task(_wait())


def list_assist_candidates(silent_sec: int | None = None) -> list[dict[str, Any]]:
    """Бекап: human-чати з тишею ≥1 хв (якщо точний таймер пропустив / рестарт)."""
    silent_sec = MANAGER_SILENT_SEC if silent_sec is None else silent_sec
    cutoff = int(time.time()) - ASSIST_LOOKBACK_SEC
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM conversations WHERE last_message_at>=? AND mode='human' "
            "ORDER BY last_message_at DESC LIMIT 80",
            (cutoff,),
        ).fetchall()
    out = []
    now = time.time()
    for row in rows:
        conv = dict(row)
        cid = conv["id"]
        if cid in _inflight:
            continue
        history = db.list_messages(cid, limit=20)
        silent, last_in = manager_still_silent(history)
        if not silent or not last_in:
            continue
        in_ts = int(last_in.get("created_at") or 0)
        if now - in_ts < silent_sec:
            continue
        mid = last_in.get("mid")
        if already_assisted(cid, mid):
            continue
        text = unanswered_client_text(history)
        if not text:
            continue
        out.append({
            "conv": conv,
            "text": text,
            "inbound_ts": in_ts,
            "inbound_mid": mid,
        })
    return out


def list_bot_unanswered_candidates() -> list[dict[str, Any]]:
    """Бекап: mode=bot, клієнт написав, вебхук не відповів (рестарт / пропущений sync)."""
    from . import automation, humanize, meta as meta_api

    cutoff = int(time.time()) - BOT_UNANSWERED_LOOKBACK_SEC
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM conversations WHERE last_message_at>=? AND mode='bot' "
            "ORDER BY last_message_at DESC LIMIT 80",
            (cutoff,),
        ).fetchall()
    out = []
    now = time.time()
    for row in rows:
        conv = dict(row)
        cid = conv["id"]
        if cid in _inflight:
            continue
        if meta_api.window_status(conv.get("last_user_message_at")) != "open":
            continue
        history = db.list_messages(cid, limit=20)
        silent, last_in = manager_still_silent(history)
        if not silent or not last_in:
            continue
        in_ts = int(last_in.get("created_at") or 0)
        age = now - in_ts
        if age < BOT_UNANSWERED_SEC or age > BOT_UNANSWERED_LOOKBACK_SEC:
            continue
        if automation.page_or_manager_replied_after_inbound(history):
            continue
        mid = last_in.get("mid")
        if already_assisted(cid, mid):
            continue
        text = unanswered_client_text(history)
        if not text or _PASSIVE_UNANSWERED.match(text.strip()):
            continue
        draft = db.get_draft(cid) or {}
        sit = humanize.resolve_situation(text, history=history, draft=draft)
        if sit in ("soft_ack", "later") and _last_out(history):
            continue
        if sit == "hostile" and draft.get("hostile_muted"):
            continue
        if sit == "waitlist" and draft.get("pause_sales") and _last_out(history):
            # уже відповіли waitlist / OOR — не дублювати через assist
            last_out = (_last_out(history) or {}).get("text") or ""
            if re.search(r"напишемо|з.?явиться|очіку", last_out, re.I):
                continue
        out.append({
            "conv": conv,
            "text": text,
            "inbound_ts": in_ts,
            "inbound_mid": mid,
        })
    return out


def list_followup_candidates() -> list[dict[str, Any]]:
    cutoff = int(time.time()) - ASSIST_LOOKBACK_SEC
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM conversations WHERE last_message_at>=? AND mode='bot' "
            "ORDER BY last_message_at DESC LIMIT 100",
            (cutoff,),
        ).fetchall()
    out = []
    for row in rows:
        conv = dict(row)
        history = db.list_messages(conv["id"], limit=25)
        if needs_client_followup(conv, history):
            out.append({"conv": conv})
    return out
