"""Розуміння ходу клієнта моделлю: сенс і контекст, без списку словоформ."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .config import cfg

log = logging.getLogger("understand")

_PAYLOAD = re.compile(
    r"^(ORDER_CONFIRM_|PAY_|SIZE_|CAT_|COLOR_|PRODUCT_)",
    re.I,
)

_INTENTS = (
    "price",
    "size_help",
    "measurements",
    "compare",
    "stock",
    "photo",
    "order",
    "size_down",
    "size_up",
    "decline_price",
    "decline_order",
    "waitlist",
    "later",
    "thanks",
    "hostile",
    "off_topic",
    "unclear",
    "other",
)

_SYSTEM = """Ти розбираєш повідомлення клієнта магазину одягу 13pm. Не пиши клієнту. Поверни лише JSON.

Розумій сенс і контекст переписки, не чекай ідеальних слів. Описки, суржик, «1.70/88», «1м82», обірвані фрази — нормально.
Дивись останні репліки: про яку модель і колір уже йшлося, чи менеджер уже сказав що розміру немає, чи клієнт уже відмовився.

Поля:
- intent: price | size_help | measurements | compare | stock | photo | order | size_down | size_up | decline_price | decline_order | waitlist | later | thanks | hostile | off_topic | unclear | other
- height_cm: число см або null. «1.70» / «1м82» → 170 / 182
- weight_kg: число кг або null
- size: літера S/M/L/XL/2XL/3XL/4XL або null. 2xxl/ххл = 2XL. Якщо клієнт сам назвав літеру як вибір — її. Якщо каже що ця літера велика/мала — все одно вкажи цю літеру в size, а intent = size_down / size_up
- color: олива/чорний/синій або null, якщо клієнт ЗАРАЗ просить колір
- product_query: модель зі свіжого контексту. ALPHA Softshell ≠ звичайні ALPHA. «Зимова куртка» / WOLFHART ≠ куртка SOFTSHELL. Не підміняй лінійку сусіднім SKU.
- compare: дві моделі, якщо питає різницю, інакше []
- pause_sales: true якщо відмова, очікування, образа, «подумаю», або вже сказали що розміру немає і клієнт не питає нове
- reply_needed: false якщо стікер/лайк після закритої теми або менеджер уже закрив питання

Не плутай:
- адреса / ПІБ / «пенсійний фонд» без питання про ціну → unclear, не decline_price
- «дорого» / «не по кишені» → decline_price
- порівняння моделей → compare, навіть якщо слова «відрізняються» стоять не підряд
- ціна / акція / скільки коштує → price
- «XL думаю будет большая» / «L будет мала» / «завеликий» після підбору → size_down або size_up, НЕ order і НЕ підтвердження тієї ж літери
- «дякую, якщо щось зміниться — повідомте» / «напишіть як зʼявиться» / «дайте знать» → waitlist, НЕ later і НЕ thanks
- later лише коли клієнт сам відкладає покупку («потім замовлю», «після зарплати», «подумаю»), не коли просить повідомити про наявність
- коротке «дякую» / «ок» після того як магазин уже сказав про ліміт розміру → thanks, reply_needed=false
- «не цікаво» + питання про ціну/модель в тому ж повідомленні → price, не decline_price
"""


def _empty() -> dict[str, Any]:
    return {
        "ok": False,
        "intent": "other",
        "height_cm": None,
        "weight_kg": None,
        "size": None,
        "color": None,
        "product_query": None,
        "compare": [],
        "pause_sales": False,
        "reply_needed": True,
    }


def _as_int(value: Any, lo: int, hi: int) -> int | None:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    if lo <= n <= hi:
        return n
    return None


def normalize_understood(raw: dict | None) -> dict[str, Any]:
    data = _empty()
    if not isinstance(raw, dict):
        return data
    intent = str(raw.get("intent") or "other").strip().lower()
    data["intent"] = intent if intent in _INTENTS else "other"
    data["height_cm"] = _as_int(raw.get("height_cm"), 140, 220)
    data["weight_kg"] = _as_int(raw.get("weight_kg"), 40, 220)
    size = str(raw.get("size") or "").strip().upper().replace("Х", "X").replace("Л", "L")
    if size == "XXL":
        size = "2XL"
    data["size"] = size if size in ("S", "M", "L", "XL", "2XL", "3XL", "4XL", "5XL", "6XL") else None
    color = str(raw.get("color") or "").strip().lower() or None
    data["color"] = color
    product = str(raw.get("product_query") or "").strip() or None
    data["product_query"] = product[:80] if product else None
    compare = raw.get("compare") or []
    if isinstance(compare, str):
        compare = [p.strip() for p in re.split(r"[,/]| і | vs ", compare) if p.strip()]
    data["compare"] = [str(x).strip()[:40] for x in compare if str(x).strip()][:2]
    data["pause_sales"] = bool(raw.get("pause_sales"))
    data["reply_needed"] = bool(raw.get("reply_needed", True))
    data["ok"] = True
    if data["height_cm"] and data["weight_kg"] and data["intent"] in ("other", "size_help"):
        data["intent"] = "measurements"
    return data


def situation_from_intent(intent: str | None) -> str | None:
    return {
        "decline_price": "price_decline",
        "decline_order": "order_decline",
        "waitlist": "waitlist",
        "later": "later",
        "thanks": "soft_ack",
        "hostile": "hostile",
    }.get(intent or "")


def canonicalize_inbound(text: str, understood: dict | None) -> str:
    """Дописати канонічні факти з розуміння, щоб далі працювали ціна/склад/розмір."""
    u = understood or {}
    if not u.get("ok"):
        return text
    bits = [text or ""]
    if u.get("height_cm") and u.get("weight_kg"):
        bits.append(f"{u['height_cm']} {u['weight_kg']}")
    elif u.get("height_cm"):
        bits.append(f"зріст {u['height_cm']}")
    elif u.get("weight_kg"):
        bits.append(f"вага {u['weight_kg']}")
    intent = u.get("intent")
    if intent == "size_down" and u.get("size"):
        bits.append(f"{u['size']} буде великий")
    elif intent == "size_up" and u.get("size"):
        bits.append(f"{u['size']} буде малий")
    elif u.get("size") and intent not in ("size_down", "size_up"):
        bits.append(str(u["size"]))
    if u.get("color"):
        bits.append(str(u["color"]))
    if u.get("product_query"):
        bits.append(str(u["product_query"]))
    if intent == "compare" and len(u.get("compare") or []) >= 2:
        bits.append("порівняй " + " і ".join(u["compare"][:2]))
    if intent == "price":
        bits.append("яка ціна")
    return "\n".join(b for b in bits if b).strip()


def _history_blob(history: list[dict] | None, limit: int = 10) -> str:
    lines = []
    for m in (history or [])[-limit:]:
        who = "клієнт" if m.get("direction") == "in" else "магазин"
        body = (m.get("text") or "").strip()
        if body:
            lines.append(f"{who}: {body[:280]}")
    return "\n".join(lines)


async def understand_turn(
    text: str,
    history: list[dict] | None = None,
    draft: dict | None = None,
) -> dict[str, Any]:
    """Один короткий виклик моделі: що клієнт має на увазі в цьому контексті."""
    raw_text = (text or "").strip()
    if not raw_text or _PAYLOAD.match(raw_text):
        return _empty()
    if not cfg.openai_api_key:
        return _empty()
    try:
        from openai import AsyncOpenAI
        from .agent import _completion_kwargs, agent_params
    except Exception:
        return _empty()

    params = agent_params()
    draft = draft or {}
    draft_bits = {
        k: draft.get(k)
        for k in (
            "interest_product_name",
            "fit_size",
            "color_pref",
            "height_cm",
            "weight_kg",
            "pause_sales",
            "out_of_range_notified",
        )
        if draft.get(k) not in (None, "", False)
    }
    user = (
        f"Чернетка: {json.dumps(draft_bits, ensure_ascii=False)}\n"
        f"Останні репліки:\n{_history_blob(history)}\n\n"
        f"Зараз клієнт: {raw_text[:1200]}"
    )
    try:
        client = AsyncOpenAI(api_key=cfg.openai_api_key)
        resp = await client.chat.completions.create(
            model=params["model"],
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": user},
            ],
            response_format={"type": "json_object"},
            **_completion_kwargs(params["model"], max_tokens=280, temperature=0),
        )
        content = (resp.choices[0].message.content or "").strip()
        parsed = json.loads(content) if content else {}
        return normalize_understood(parsed)
    except Exception:
        log.exception("understand_turn")
        return _empty()
