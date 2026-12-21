"""Патерни живої переписки: тон 13pm, один крок, без «ти» і роботизму."""
from __future__ import annotations

import re
from . import retail, style

# Не наш магазин — не розгортати сторонні прайси
_OFF_TOPIC = re.compile(
    r"zond\b|розробк\w*\s+сайт|лендінг|маркетинг[\s-]стратег|чат[\s-]?бот|"
    r"прайс\s*\(|/usd\b|долар",
    re.I,
)
# Жарт / особисте / «хто на фото» — навіть при активній чернетці не пушити ПІБ
_NONSENSE_CHAT = re.compile(
    r"это\s+тво[йи]\s+сын|це\s+тві[йі]\s+син|хто\s+(?:це|на\s+фото)|"
    r"who\s+is\s+(?:this|he|she)|твій\s+хлопчик|твоя\s+доч|"
    r"познаком|dating|сватай|виходиш\s+зам[іу]ж",
    re.I,
)
_RETAIL_SIGNAL = re.compile(
    r"13pm|тактич|штан|куртк|худі|кофт|wolf|вольф|bravo|браво|alpha|альф\w*|"
    r"delta|дельт\w*|zulu|зулу|softshell|розмір|зріст|ваг|нової\s+пошт|накладн|"
    r"cat_pants|cat_jacket|замовити|наявн",
    re.I,
)

_TRIVIAL_ACK = re.compile(
    r"^(ок|ok|okay|хорошо|добре|ладно|принят\w*|прийняв|прийнято|супер|клас|"
    r"домовились|зрозуміл\w*|понял\w*|\+|👍|👌|✅|🙏)\s*[!.,]*$",
    re.I,
)


_PARCEL_HOLD = re.compile(
    r"нема[єе]\s+змоги\s+забр|не\s*можу\s+забр|сиджу\s+на\s+позиц|"
    r"наступн\w+\s+тижн.{0,40}(оплач|замов)|"
    r"зберіганн\w*\s+посил|посилк\w*.{0,30}поверн|"
    r"вибач\w+.{0,120}(забр|посил|оплач|незручн)",
    re.I,
)
_PRICE_DECLINE = re.compile(
    r"без\s+скидк|без\s+знижк|не\s+интерес|не\s+цікав|"
    r"дорого|ціна\s+не\s+підход|не\s+підход\w+\s+цін|"
    r"не\s+по\s+кишен|"
    r"пенсіонер.{0,24}(?:дорог|не\s+потягну|не\s+по\s+кишен)",
    re.I,
)
# «Ні» після «Бажаєте замовити?» — не питать зріст знову
_ORDER_DECLINE = re.compile(
    r"^(ні|нет|не\s+треба|не\s+потрібн\w*|не\s+хочу|не\s+буду|no|не)\s*[!?.]*$",
    re.I,
)
_LATER = re.compile(
    r"пізніше|зарплат|не\s+зараз|потім\s+замов|ще\s+не\s+получив|"
    r"напишу\s+пізніше|коли\s+буду\s+готов|"
    r"подума\w+|ще\s+подума|надо\s+подума|роздума\w*|"
    r"як\s+вирішу|знайду\s+час|найду\s+час",
    re.I,
)
_WAITLIST = re.compile(
    r"повідомт\w+|напиш\w+\s+коли\s+з|як\s+буде.{0,24}розмір|"
    r"буду\s+чекат|чекатиму|як\s+з.?явит|"
    r"очіку\w+|подожд\w*|почека\w+|"
    r"чека\w*\s+на\s+(?:чорн|олив|син|кольор|колір|размер|розмір)|"
    r"тоді\s+очіку|ок\s+тоді\s+очіку|"
    r"якщо\s+щось\s+змін|якщо\s+з.?яв|"
    r"дайте\s+знат|дайте\s+знать|скажіть\s+як|"
    r"напиш\w*.{0,24}(?:мені|мене|будь\s+ласка).{0,40}(?:з.?яв|змін|онов|розмір|размер)|"
    r"keep\s+me\s+(?:posted|updated)|let\s+me\s+know",
    re.I,
)
# Магазин уже закрив тему великих розмірів / пошиття — не «напишіть коли будете готові»
_CLOSED_SIZE_TOPIC = re.compile(
    r"максимум\s*4|максимум\s*5|максимальн\w*\s*4|"
    r"відшива\w*|поши\w*.{0,24}(?:тільки|только).{0,12}опт|"
    r"немає\s+вашого\s+розмір|немає\s+підходящ|"
    r"може\s+бути\s+мал|з.?являться\s+більш|"
    r"4\s*[-–/]?\s*5\s*хл|5\s*[-–/]?\s*6\s*хл|"
    r"індивідуальн\w*.{0,20}опт",
    re.I,
)
# Образи / «відчепіться» / чорний список — далі бот мовчить
_HOSTILE = re.compile(
    r"пошл[иі]\s+на\s+х|"
    r"\b(на\s+хуй|нахуй|нахер|іди\s+на|иди\s+на)\b|"
    r"\b(ху[йіє]|бляд|сук[ао]|пизд|ебан|ёбан|мудак|мудил|твар|тварь|дебіл|идиот)\b|"
    r"чорн\w*\s+спис|черн\w*\s+спис|blacklist|"
    r"блок(ує|уете|ируе)|заблок|"
    r"не\s+пиш(іть|и)|відчеп|отстаньте|отвали|"
    r"більше\s+не\s+(пиш|турб|дзвон)|enough|fuck\s+off|leave\s+me|"
    r"🖕|"
    r"кто\s+где\s+срал|хто\s+де\s+срав",
    re.I,
)


_SOFT_ACK_BLOCK = re.compile(
    r"розмір|размер|наявн|цін|цена|скільки|сколько|фото|фотк|замов|підібр|є\s*\?|"
    r"ваг[аи]|зріст|рост|см\b|кг\b|хл|xl\b|обмін|обмен|\d{2,3}|"
    r"колір|цвет|сині|чорн|олива|olive|цікав|хочу|бер[уемо]|"
    r"темно[\s-]?син",
    re.I,
)


def inbound_situation(text: str) -> str | None:
    """Не-продаж: вибачення за посилку, відмова від ціни, коротке «+»."""
    t = (text or "").strip()
    if not t:
        return None
    if _HOSTILE.search(t):
        return "hostile"
    if _PARCEL_HOLD.search(t):
        return "parcel_hold"
    if _PRICE_DECLINE.search(t):
        return "price_decline"
    if _ORDER_DECLINE.match(t):
        return "order_decline"
    if _WAITLIST.search(t):
        return "waitlist"
    if _LATER.search(t):
        return "later"
    # «72 розмір є? дякую» — не soft_ack: є запит, дякую лише ввічливість
    if is_soft_ack(t):
        return "soft_ack"
    if (
        re.search(r"дякую|спасибі|спасибо", t, re.I)
        and len(t) < 120
        and not _SOFT_ACK_BLOCK.search(t)
        and not _WAITLIST.search(t)
    ):
        return "soft_ack"
    return None


def history_closed_size_topic(history: list[dict] | None, *, limit: int = 8) -> bool:
    """Менеджер/бот уже сказали про ліміт розміру / пошиття під ОПТ."""
    for m in (history or [])[-limit:]:
        if m.get("direction") != "out":
            continue
        if _CLOSED_SIZE_TOPIC.search(m.get("text") or ""):
            return True
    return False


# Абсолютні: ніколи не даунгрейдити в later/thanks
_ABSOLUTE_SITUATIONS = frozenset({"hostile", "parcel_hold", "waitlist"})
# Відмови — жорсткі, але модель може зняти, якщо бачить товарний запит
_DECLINE_SITUATIONS = frozenset({"price_decline", "order_decline"})
_HARD_SITUATIONS = _ABSOLUTE_SITUATIONS | _DECLINE_SITUATIONS
_REQUEST_INTENTS = frozenset({
    "price", "compare", "measurements", "size_help", "stock", "photo",
    "order", "size_down", "size_up", "off_topic", "other", "unclear",
})
_QUIET_AFTER_CLOSE = frozenset({"later", "soft_ack"})


def _wants_notify(text: str) -> bool:
    """Клієнт просить повідомити про наявність / зміну — waitlist, не later."""
    return bool(_WAITLIST.search(text or ""))


def resolve_situation(
    text: str,
    *,
    understood: dict | None = None,
    history: list[dict] | None = None,
    draft: dict | None = None,
) -> str | None:
    """Єдине рішення ситуації: контекст + модель, без взаємних перебивань.

    Пріоритет:
    1) hostile / parcel_hold / waitlist з тексту;
    2) notify-me → waitlist (навіть якщо модель сказала later/thanks);
    3) decline з тексту, якщо модель не бачить товарний запит;
    4) після OOR/pause — later/thanks → тихий soft_ack, не «коли будете готові»;
    5) size_down/up — не situation-шаблон;
    6) модель може підняти waitlist/decline або зняти хибний soft_ack.
    """
    draft = draft or {}
    u = understood if isinstance(understood, dict) else {}
    rule = inbound_situation(text)
    ai_intent = (u.get("intent") if u.get("ok") else None) or None
    ai_sit = None
    if ai_intent:
        from . import understand as _und
        ai_sit = _und.situation_from_intent(ai_intent)

    closed = (
        bool(draft.get("out_of_range_notified"))
        or history_closed_size_topic(history)
    )
    paused = closed or bool(draft.get("pause_sales"))
    notify = _wants_notify(text or "")

    # 1) Абсолютні з тексту
    if rule in _ABSOLUTE_SITUATIONS:
        return rule

    # 2) Notify-me / AI waitlist завжди waitlist (later/thanks моделі не перебивають)
    if notify or ai_intent == "waitlist" or ai_sit == "waitlist":
        return "waitlist"

    # 3) Відмови з тексту — знімаємо лише якщо модель бачить запит (ціна/товар у тому ж повідомленні)
    if rule in _DECLINE_SITUATIONS:
        if ai_intent in _REQUEST_INTENTS:
            return None
        return rule

    # 4) Підбір «великий/малий» — не later/thanks-шаблон
    if ai_intent in ("size_down", "size_up"):
        return None

    # 5) Після ліміту / pause_sales: не «напишіть коли будете готові»
    if paused:
        # коротке «напишіть мені» після ліміту ≈ «дайте знати»
        if (
            re.search(r"напиш\w*.{0,16}(?:мені|мене)", text or "", re.I)
            and not _LATER.search(text or "")
            and not _SOFT_ACK_BLOCK.search(text or "")
        ):
            return "waitlist"
        if (
            rule in _QUIET_AFTER_CLOSE
            or ai_sit in _QUIET_AFTER_CLOSE
            or is_soft_ack(text or "")
        ):
            return "soft_ack"

    # 6) Модель: decline / hostile
    if ai_sit in _HARD_SITUATIONS:
        return ai_sit

    # 7) Модель бачить товарний запит — знімаємо хибний soft_ack/later
    if ai_intent in _REQUEST_INTENTS and rule in _QUIET_AFTER_CLOSE:
        return None

    # 8) later з тексту (подумаю / після зарплати) б'є thanks моделі
    if rule == "later":
        return "later"

    # 9) Модель later/thanks лише якщо правило не суперечить
    if ai_sit in _QUIET_AFTER_CLOSE and rule is None:
        return ai_sit
    if ai_sit and rule is None:
        return ai_sit

    return rule


def hostile_reply() -> str:
    """Одна коротка відповідь без товару — далі тиша."""
    return "Зрозуміло. Більше не турбуватимемо."


def parcel_hold_reply() -> str:
    return (
        "Зрозуміло, без проблем 👌 "
        "Коли будете на місці — напишіть, оформимо знову. Бережіть себе."
    )


def later_reply() -> str:
    return style.line("ack_soft")


def waitlist_reply(draft: dict | None = None) -> str:
    d = draft or {}
    color = (d.get("color_pref") or "").strip()
    if color:
        return f"Добре 👌 Як зʼявиться {color} — одразу напишемо, нічого не оформлюємо."
    size = (d.get("fit_size") or "").strip()
    if size:
        return f"Добре 👌 Як зʼявиться {size} — одразу напишемо, нічого не оформлюємо."
    return "Добре 👌 Як зʼявиться — одразу напишемо, нічого зараз не оформлюємо."


def price_decline_reply(draft: dict | None) -> str:
    d = draft or {}
    item = (d.get("items") or [{}])[0] if d.get("items") else {}
    if not isinstance(item, dict):
        item = {}
    name = item.get("name") or d.get("interest_product_name")
    price = item.get("price")
    old = item.get("old_price")
    if (not name or not price) and d.get("interest_product_id"):
        from . import db
        prod = db.get_catalog_product(int(d["interest_product_id"])) or {}
        name = name or prod.get("name")
        price = price if price is not None else prod.get("price")
    if name and price and old and int(old) > int(price):
        return (
            f"Розумію 👌 {name} зараз {price} грн замість {old} — уже зі знижкою. "
            "Якщо не заходить — нічого не оформлюємо."
        )
    if name and price:
        return (
            f"Розумію 👌 {name} — {price} грн. "
            "Без додаткової знижки не тисну; напишіть, якщо передумаєте."
        )
    return "Розумію 👌 Без знижки не оформлюємо. Якщо зʼявиться інший варіант — пишіть."


def order_decline_reply(draft: dict | None = None) -> str:
    """Коротке «ні» після пропозиції оформити — без нового size-ask."""
    return style.line("order_decline")


def is_soft_ack(text: str) -> bool:
    """Коротке «ок/хорошо/дякую» без нового запиту."""
    t = (text or "").strip()
    if not t or len(t) > 80:
        return False
    if _TRIVIAL_ACK.match(t):
        return True
    if re.fullmatch(r"(дякую|спасибі|спасибо|благодарю)[!.,\s]*", t, re.I):
        return True
    return False

# Розмова «на ти» ламає довіру в Instagram
_INFORMAL_TY = re.compile(
    r"\b(тебе|тобі|твій|твоя|твоє|твої|хочеш|можеш|скинь\s+мені)\b",
    re.I,
)
_INFORMAL_REPL = {
    "тебе": "вас",
    "тобі": "вам",
    "твій": "ваш",
    "твоя": "ваша",
    "твоє": "ваше",
    "твої": "ваші",
    "хочеш": "бажаєте",
    "можеш": "можете",
}

_AI_BOILERPLATE = re.compile(
    r"(?i)(я\s+ai[\s-]?асистент|zond\s+assistant|консультант\s+агенці)",
)

_DUP_SIZE_ASK = re.compile(
    r"([^.!?\n]{0,80}зріст[^.!?\n]{0,80}ваг[^.!?\n]{0,80}[.!?])",
    re.I,
)


def _blob(text: str, history: list[dict] | None, limit: int = 6) -> str:
    parts = [text or ""]
    for m in (history or [])[-limit:]:
        if m.get("direction") == "in":
            parts.append(m.get("text") or "")
    return "\n".join(p for p in parts if p).strip()


def is_retail_context(text: str, history: list[dict] | None = None, draft: dict | None = None) -> bool:
    d = draft or {}
    if d.get("interest_product_id") or d.get("items") or d.get("fit_size"):
        return True
    if _RETAIL_SIGNAL.search(_blob(text, history)):
        return True
    return False


def garbled_dump_reply(text: str) -> str | None:
    """Довгий обривок адреси/ПІБ без запиту — не цінова відмова і не продаж."""
    t = (text or "").strip()
    if len(t) < 80 or "?" in t:
        return None
    if _RETAIL_SIGNAL.search(t):
        return None
    if re.search(r"цін|цена|розмір|зріст|ваг|замов|фото", t, re.I):
        return None
    if re.search(r"област|вул\.?|район|фонд|привокзальн", t, re.I) and len(t.split()) >= 12:
        return (
            "Не зовсім зрозумів повідомлення 👌 "
            "Напишіть, будь ласка, модель або зріст і вагу — підкажу."
        )
    return None


def off_topic_redirect(text: str, history: list[dict] | None = None, draft: dict | None = None) -> str | None:
    """Коротко повернути до магазину, якщо явно не про 13pm."""
    t = (text or "").strip()
    # «Это твой сын?» при активній чернетці — не оформлювати відправку
    if t and _NONSENSE_CHAT.search(t) and not _RETAIL_SIGNAL.search(t):
        return style.line("off_topic_soft")
    if is_retail_context(text, history, draft):
        return None
    blob = _blob(text, history)
    if len(blob) < 8:
        return None
    if not _OFF_TOPIC.search(blob):
        return None
    return style.line("off_topic")


def trivial_ack_reply(text: str, draft: dict | None) -> str | None:
    t = (text or "").strip()
    if not _TRIVIAL_ACK.match(t):
        return None
    stage = retail.order_stage(draft)
    if stage in (
        retail.STAGE_CONTACTS,
        retail.STAGE_CONFIRM,
        retail.STAGE_PAY,
        retail.STAGE_DONE,
    ):
        return None
    return style.line("ack_soft")


def polish_outbound(text: str) -> str:
    """Фінальна правка перед відправкою клієнту."""
    t = (text or "").strip()
    if not t:
        return t

    def ty_sub(m: re.Match) -> str:
        key = m.group(1).lower()
        repl = _INFORMAL_REPL.get(key, m.group(0))
        if m.group(0)[0].isupper():
            return repl.capitalize()
        return repl

    t = _INFORMAL_TY.sub(ty_sub, t)
    t = _AI_BOILERPLATE.sub("", t)
    t = re.sub(r"\*\*|__", "", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", t)

    # Два підряд прохання зріст/вага — лишаємо одне
    found = _DUP_SIZE_ASK.findall(t)
    if len(found) > 1:
        for dup in found[1:]:
            t = t.replace(dup, "", 1)
        t = re.sub(r"\n{3,}", "\n\n", t).strip()

    # Не більше ~520 символів без явної структури списку
    if len(t) > 520 and "\n•" not in t and t.count("\n") < 3:
        chunks = re.split(r"(?<=[.!?])\s+", t)
        out: list[str] = []
        n = 0
        for ch in chunks:
            if n + len(ch) > 480:
                break
            out.append(ch)
            n += len(ch) + 1
        if out:
            t = " ".join(out).strip()

    return re.sub(r"[ \t]{2,}", " ", t).strip()


def measures_ack(*, product_name: str | None = None) -> str:
    if product_name:
        return style.line("measures_ack_product", name=product_name)
    return style.line("measures_ack")


def should_repeat_icebreaker_nudge(history: list[dict], text: str) -> bool:
    """Другий клік icebreaker — максимум один мʼякий пінг, далі тиша."""
    from . import automation

    if not automation.is_size_icebreaker(text or ""):
        return False
    # Уже просили заміри в чаті — не пінгувати взагалі
    if automation.recently_asked_measurements(history):
        return False
    n = 0
    for m in history:
        if m.get("direction") != "in":
            continue
        if automation.is_size_icebreaker(m.get("text") or ""):
            n += 1
    # Лише рівно на 2-му кліку; 3+ — мовчати
    return n == 2


def llm_human_hints(draft: dict | None, history: list[dict]) -> str:
    """Додаткові правила для моделі в цьому ході."""
    lines = [
        "Людський стиль (обовʼязково):",
        "- Як у реальному директі: коротко, тепло, своїми словами — не скрипт колл-центру.",
        "- Одне повідомлення = одна дія або одне питання.",
        "- Не дублюй те, що page/бот уже написали в останніх 3–4 репліках.",
        "- «Ваш/вам», без «ти/тобі». Без markdown і без ![фото](url).",
        "- Якщо лише зріст/вага — коротко «дякую», потім розмір/наявність.",
        "- Не канцелярит («здійснюємо», «проінформовано»). Не представляйся як AI.",
    ]
    outs = [m for m in history[-6:] if m.get("direction") == "out" and (m.get("text") or "").strip()]
    if outs:
        last = (outs[-1].get("text") or "")[:160]
        lines.append(f"- Останнє вихідне в чаті: «{last}» — не повторюй той самий CTA.")
    if (draft or {}).get("meta_asked_size"):
        lines.append("- Meta вже просила параметри — не питай зріст/вагу вдруге; чекай цифри або відповідай по суті.")
    if (draft or {}).get("pause_sales"):
        lines.append("- Продаж на паузі: не пропонуй розмір і не проси контакти.")
    elif (draft or {}).get("fit_size"):
        lines.append(
            f"- У чернетці є розмір {(draft or {}).get('fit_size')} — це фон. "
            "Згадуй його лише якщо клієнт зараз про товар або замовлення. Не питай зріст знову."
        )
    if (draft or {}).get("out_of_range_notified"):
        lines.append(
            "- Клієнт поза розмірним рядом — не пропонуй 4XL як «підійде»; "
            "скажи, що напишемо, коли зʼявиться більший. Не згадуй бота чи «менеджера» окремо."
        )
    lines.append("- Не пиши «актуально ще?» і не повторюй ту саму фразу двічі підряд.")
    return "\n".join(lines)