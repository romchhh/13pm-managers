"""Коли діалог має підхопити жива людина.

Явні випадки вирішуються тут, без виклику моделі. Складний розмір і відсутні
дані лишаються інструменту handoff_human.
"""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from . import style

KYIV = ZoneInfo("Europe/Kyiv")

# (шаблон, причина для оператора). Порядок: спершу те, що не можна сплутати з FAQ.
_RULES: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"(позов\w*|поклич\w*|зв.?язатис\w*|зв.?яжіть|переключ\w*|передай\w*|"
            r"(?<![А-Яа-яІіЇїЄєҐґA-Za-z])дай\w*|потріб\w*)"
            r".{0,30}(менеджер|оператор|людин)"
            r"|з\s+(менеджер|оператор|людин)"
            r"|живу?\s+людин"
            r"|менеджер\s+з\s+ва\w*\s+зв"
            r"|уточн\w*\s+у\s+менеджер",
            re.I,
        ),
        "клієнт просить менеджера",
    ),
    (
        re.compile(
            r"(?<!\w)(опт(?:ом|ова|ові|овий|ову|ове|ових)?|гурт(?:ом|ов\w{0,4})?|"
            r"співпрац\w*|дропшип\w*)(?!\w)",
            re.I,
        ),
        "опт або співпраця",
    ),
    (
        re.compile(r"індивідуальн\w*.{0,20}(пошив|замов)|пошив\s+на\s+замов|пошиття\s+під", re.I),
        "індивідуальне замовлення",
    ),
    (
        re.compile(r"скарг|претенз|обман|шахра|жахлив|конфлікт", re.I),
        "скарга",
    ),
    (
        re.compile(
            r"брак|дефект|дірк|порван|прийшл\w+\s+не\s+те|не\s+той\s+товар|неправильн\w+\s+товар",
            re.I,
        ),
        "брак або не той товар",
    ),
    (
        re.compile(
            r"хочу\s+повернути|оформити\s+повернен|заявк\w*\s+на\s+повернен|"
            r"хочу\s+обмін|обміняти\s+(замов|товар)|"
            # чисте повернення без уточнення розміру — одразу людина
            r"(?<!\w)повернути\s+(товар|замов|кошт)|грош[іі]\s+назад",
            re.I,
        ),
        "повернення або обмін замовлення",
    ),
    # Оплата / «ТТН не той» — спочатку бот (нове посилання / статус), не одразу human.
    (
        re.compile(
            r"замовлення\s+не\s+прийшл|не\s+отримав\w*\s+посил|"
            r"втратил\w+\s+посил|посилка\s+не\s+прийшл",
            re.I,
        ),
        "проблема із замовленням",
    ),
    (
        re.compile(r"самовивіз|забрати\s+(самостійно|в\s+києві)|приїду\s+забрати", re.I),
        "самовивіз",
    ),
    (
        re.compile(
            r"сповіст\w*\s+коли|напиш\w*\s+коли\s+з.?яв|чека\w*\s+5\s*-?\s*6\s*xl|"
            r"передайте?\s+менеджер|покличте?\s+менеджер",
            re.I,
        ),
        "очікує менеджера / більший розмір",
    ),
]


def detect(text: str) -> str | None:
    """Причина ескалації або None, якщо бот має відповісти сам."""
    folded = (text or "").strip()
    if not folded:
        return None
    for pattern, reason in _RULES:
        if pattern.search(folded):
            return reason
    return None


def on_shift(moment: datetime | None = None) -> bool:
    moment = moment or datetime.now(KYIV)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=KYIV)
    else:
        moment = moment.astimezone(KYIV)
    return moment.weekday() < 5 and 9 <= moment.hour < 18


def customer_text(moment: datetime | None = None, *, soft: bool = False) -> str:
    if soft:
        return style.PHRASES["clarify_manager"]
    return style.PHRASES["handoff_on"] if on_shift(moment) else style.PHRASES["handoff_off"]
