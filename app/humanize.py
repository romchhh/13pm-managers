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


def off_topic_redirect(text: str, history: list[dict] | None = None, draft: dict | None = None) -> str | None:
    """Коротко повернути до магазину, якщо явно не про 13pm."""
    if is_retail_context(text, history, draft):
        return None
    blob = _blob(text, history)
    if len(blob) < 8:
        return None
    if not _OFF_TOPIC.search(blob):
        return None
    return style.PHRASES.get(
        "off_topic",
        "Це здається не про наш магазин одягу 😊 Підкажу по штанах, куртках і розмірах 13pm — що шукаєте?",
    )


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
    return style.PHRASES.get("ack_soft", "Добре 👌 Я на зв'язку — напишіть, коли будете готові продовжити.")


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
        return style.PHRASES.get(
            "measures_ack_product",
            "Дякую 👌 Зараз підберу розмір по {name} і перевірю наявність.",
        ).format(name=product_name)
    return style.PHRASES.get(
        "measures_ack",
        "Дякую 👌 Зараз підберу розмір і перевірю наявність.",
    )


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
        "- Одне повідомлення = одна дія або одне питання.",
        "- Не дублюй те, що page/бот уже написали в останніх 3–4 репліках.",
        "- Звертайся «ваш/вам», без «ти/тобі». Без markdown і без ![фото](url).",
        "- Якщо клієнт надіслав лише зріст/вагу — спочатку коротко «дякую», потім розмір/наявність.",
        "- Не представляйся як AI або стороння агенція.",
    ]
    outs = [m for m in history[-6:] if m.get("direction") == "out" and (m.get("text") or "").strip()]
    if outs:
        last = (outs[-1].get("text") or "")[:160]
        lines.append(f"- Останнє вихідне в чаті: «{last}» — не повторюй той самий CTA.")
    if (draft or {}).get("meta_asked_size"):
        lines.append("- Meta вже просила параметри — не питай зріст/вагу вдруге; чекай цифри або відповідай по суті.")
    if (draft or {}).get("fit_size"):
        lines.append(
            f"- Розмір уже є: {(draft or {}).get('fit_size')}. "
            "НЕ питай зріст/вагу. Далі — модель/наявність/ПІБ+телефон+НП."
        )
    if (draft or {}).get("out_of_range_notified"):
        lines.append("- Клієнт поза розмірним рядом — не пропонуй 4XL як «підійде», лише мʼяка допомога/менеджер.")
    lines.append("- Не пиши «актуально ще?» і не повторюй ту саму фразу двічі підряд.")
    return "\n".join(lines)