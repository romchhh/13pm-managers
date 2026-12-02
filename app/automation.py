"""Автоповідомлення Meta (реклама / icebreakers / FAQ) — не вважати ручним режимом."""
from __future__ import annotations

import re

from . import style

# Кліки з привітання / питань реклами → той самий інтент «підібрати розмір».
_ICEBREAKER_SIZE = re.compile(
    r"чи\s+є\s+мій\s+розмір"
    r"|допомо(жи|жіть).{0,24}підібр"
    r"|підібр\w*\s+розмір"
    r"|хочу\s+замовити\s+зі\s+знижк"
    r"|замовити\s+зі\s+знижк"
    r"|get[\s_]?started",
    re.I,
)

_ASKS_MEASURES = re.compile(
    r"зріст.{0,40}ваг|ваг.{0,40}зріст|підбер\w*.{0,20}розмір|розмір.{0,30}30\s*секунд|відповім\s+одразу",
    re.I,
)


def is_size_icebreaker(text: str) -> bool:
    """Кнопка/питання з рекламного привітання про розмір або знижку."""
    return bool(_ICEBREAKER_SIZE.search((text or "").strip()))


def is_automated_page_echo(text: str) -> bool:
    """Echo від Meta FAQ / greeting — це не оператор у ручному інбоксі."""
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if _ASKS_MEASURES.search(low):
        return True
    for key in (
        "size_ask",
        "size_ask_fast",
        "size_help",
        "size_ok",
        "size_ok_product",
        "size_missing",
        "order_ready",
        "order_ready_sized",
    ):
        phrase = (style.PHRASES.get(key) or "").strip().lower()
        if phrase and phrase[:36] in low:
            return True
    # Типові заготовки Meta Ads greeting
    if "діє знижка" in low and "зріст" in low:
        return True
    if "з радістю допоможу" in low and "зріст" in low:
        return True
    if "підкажу розмір" in low and "зріст" in low:
        return True
    return False


def recently_asked_measurements(messages: list[dict], *, limit: int = 6) -> bool:
    """Чи вже просили зріст/вагу (бот або авто-FAQ сторінки)."""
    for m in messages[-limit:]:
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "")
        if _ASKS_MEASURES.search(body) or ("зріст" in body.lower() and "ваг" in body.lower()):
            return True
    return False
