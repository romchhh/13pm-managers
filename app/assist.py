"""Бот-асистент менеджера: нічні базові відповіді, підхоплення тиші, follow-up 30 хв."""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from . import db, handoff, shop, sizing, style

log = logging.getLogger("assist")

# Клієнт написав, менеджер мовчить → бот підхоплює
MANAGER_SILENT_DAY_SEC = 8 * 60
MANAGER_SILENT_NIGHT_SEC = 0  # вночі — одразу на «безпечні» інтенти
# Менеджер/бот написав, клієнт мовчить → м'яке нагадування
CLIENT_SILENT_FOLLOWUP_SEC = 30 * 60
FOLLOWUP_COOLDOWN_SEC = 10 * 3600
ASSIST_LOOKBACK_SEC = 36 * 3600

_PHONE = re.compile(r"(?:\+?380|80|0)\d{9}\b|\b\d{10,12}\b")
_NP = re.compile(
    r"відділен|отделен|нов(а|ої|ую)?\s*пошт|н\.?\s*п\.?|пошта|отд\.|warehouse|np\b",
    re.I,
)
_CITY = re.compile(
    r"місто|город|київ|львів|харків|одес|дніпр|запоріж|вінниц|полтав|черкас|"
    r"микола|хмельниц|рівн|терноп|луцьк|івано|чернів|ужгород|крив|небесн|вул\.|просп",
    re.I,
)
_NUMBERED = re.compile(r"(?:^|\n)\s*[1-4][.)]\s*\S", re.M)
_SAFE_NIGHT = re.compile(
    r"зріст|ваг\w*|розмір|замов|оформ|відділен|телефон|піб|нов(а|ої)\s*пошт|"
    r"цін[ауи]|скільки|є\s+в\s+наявност|доставк",
    re.I,
)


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
    return False


def looks_like_order_details(text: str, history: list[dict] | None = None) -> bool:
    """Клієнт скинув дані для відправки: ПІБ / телефон / місто / відділення."""
    t = (text or "").strip()
    if not t or len(t) < 8:
        return False
    phone = bool(_PHONE.search(t)) or len(shop.normalize_phone(t)) >= 10
    np_hit = bool(_NP.search(t))
    city_hit = bool(_CITY.search(t))
    numbered = len(_NUMBERED.findall(t)) >= 2
    # Повний блок даних
    if phone and (np_hit or city_hit or numbered):
        return True
    if numbered and (phone or np_hit or city_hit):
        return True
    # Відповідь лише відділенням після запиту менеджера/бота
    if (np_hit or city_hit) and re.search(r"\d", t) and (
        _recently_asked_delivery(history) or len(t) >= 20
    ):
        return True
    return False


def order_thanks_text() -> str:
    return (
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


def should_assist_now(conv: dict, text: str, history: list[dict] | None = None) -> bool:
    """Чи бот має відповісти прямо зараз (навіть якщо mode=human)."""
    history = history if history is not None else db.list_messages(conv["id"], limit=30)
    text = (text or "").strip()
    if not text:
        return False

    # База: дані замовлення / заміри — завжди можна відповісти (і вночі теж)
    if looks_like_order_details(text, history):
        return True
    if sizing.parse_measurements(text).get("complete"):
        return True

    mode = (conv.get("mode") or "bot")
    if mode == "bot":
        return True

    night = is_night()
    if night and _SAFE_NIGHT.search(text):
        return True

    last_in = _last_in(history)
    last_op = _last_operator_out(history)
    # Нове повідомлення клієнта без відповіді менеджера
    if last_in and (not last_op or int(last_in.get("created_at") or 0) > int(last_op.get("created_at") or 0)):
        wait = MANAGER_SILENT_NIGHT_SEC if night else MANAGER_SILENT_DAY_SEC
        age = time.time() - int(last_in.get("created_at") or time.time())
        # На вебхуку age≈0: вдень чекаємо фон-цикл; вночі на safe — одразу
        if wait <= 0 and night:
            return bool(_SAFE_NIGHT.search(text) or looks_like_order_details(text))
        if age >= wait:
            return True
    return False


def try_order_details_reply(conv: dict, text: str, history: list[dict] | None = None) -> dict | None:
    """Миттєва відповідь на дані доставки без LLM."""
    history = history if history is not None else db.list_messages(conv["id"], limit=20)
    if not looks_like_order_details(text, history):
        return None
    draft = db.get_draft(conv["id"])
    if draft.get("order_thanks_sent"):
        return {
            "handled": True,
            "already": True,
            "say": "Дані вже прийняли раніше — не дублюй «дякуємо», коротко підтверди що все ок.",
        }
    phone = shop.normalize_phone(text)
    if phone:
        draft["phone"] = phone
    # грубий запис сирого тексту в коментар
    draft["delivery_raw"] = (text or "")[:500]
    draft["order_thanks_sent"] = True
    draft["order_thanks_at"] = int(time.time())
    db.save_draft(conv["id"], draft)
    return {"handled": True, "send": order_thanks_text(), "kind": "order_thanks"}


def needs_client_followup(conv: dict, history: list[dict] | None = None) -> bool:
    history = history if history is not None else db.list_messages(conv["id"], limit=40)
    last_out = _last_out(history)
    last_in = _last_in(history)
    if not last_out:
        return False
    out_ts = int(last_out.get("created_at") or 0)
    if time.time() - out_ts < CLIENT_SILENT_FOLLOWUP_SEC:
        return False
    if time.time() - out_ts > ASSIST_LOOKBACK_SEC:
        return False
    # Клієнт уже відповів після останнього out
    if last_in and int(last_in.get("created_at") or 0) > out_ts:
        return False
    draft = db.get_draft(conv["id"])
    last_fu = int(draft.get("followup_sent_at") or 0)
    if last_fu and time.time() - last_fu < FOLLOWUP_COOLDOWN_SEC:
        return False
    # Не пінгувати після «дякуємо за замовлення» / ТТН
    out_text = (last_out.get("text") or "").lower()
    if "дякуємо за ваше замовлення" in out_text or "накладної" in out_text:
        return False
    if draft.get("order_thanks_sent") and not draft.get("payment_url"):
        # вже подякували — follow-up не потрібен
        return False
    return True


def mark_followup_sent(conv_id: int) -> None:
    draft = db.get_draft(conv_id)
    draft["followup_sent_at"] = int(time.time())
    db.save_draft(conv_id, draft)


def followup_text() -> str:
    return style.PHRASES.get("followup") or (
        "Підкажіть, вам актуально ще? Можу оформити, щоб сьогодні відправили 🚚"
    )


def list_assist_candidates(silent_sec: int | None = None) -> list[dict[str, Any]]:
    """Human-чати з останнім вхідним без відповіді менеджера."""
    silent_sec = MANAGER_SILENT_DAY_SEC if silent_sec is None else silent_sec
    if is_night():
        silent_sec = min(silent_sec, 60)  # вночі підхоплюємо швидше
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
        history = db.list_messages(conv["id"], limit=20)
        last_in = _last_in(history)
        if not last_in:
            continue
        last_op = _last_operator_out(history)
        in_ts = int(last_in.get("created_at") or 0)
        if last_op and int(last_op.get("created_at") or 0) >= in_ts:
            continue  # менеджер уже відповів
        if now - in_ts < silent_sec:
            continue
        text = (last_in.get("text") or "").strip()
        if not text:
            continue
        # не крутити одне й те саме: якщо бот уже відповідав після цього inbound
        bot_after = False
        for m in history:
            if (
                m.get("direction") == "out"
                and (m.get("sender") or "") == "bot"
                and int(m.get("created_at") or 0) >= in_ts
            ):
                bot_after = True
                break
        if bot_after:
            continue
        out.append({"conv": conv, "text": text, "inbound_ts": in_ts})
    return out


def list_followup_candidates() -> list[dict[str, Any]]:
    cutoff = int(time.time()) - ASSIST_LOOKBACK_SEC
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM conversations WHERE last_message_at>=? "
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
