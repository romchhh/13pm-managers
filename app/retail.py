"""Патерни fashion-retail AI: intent router, стадії замовлення, FAQ, cross-sell."""
from __future__ import annotations

import logging
import re
from typing import Any

from . import knowledge, style

log = logging.getLogger("retail")

# Стадії покупки
STAGE_DISCOVER = "discover"
STAGE_FIT = "fit"
STAGE_PRODUCT = "product"
STAGE_STOCK = "stock"
STAGE_CONTACTS = "contacts"
STAGE_CONFIRM = "confirm"
STAGE_PAY = "pay"
STAGE_DONE = "done"

# Продуктові інтенти вище FAQ — інакше «скільки йде wolfhart» краде FAQ
_INTENTS = (
    ("greeting", re.compile(r"^(привіт|вітаю|добрий\s+(день|вечір|ранок)|hello|hi)[!.,\s]*$", re.I)),
    ("size_chart", re.compile(
        r"розмірн\w*\s+сітк|сітк\w*\s+розмір|таблиц\w*\s+розмір|"
        r"обхват\w*\s+(?:груд|пояс|бедр)|size\s*chart|сітку\b",
        re.I,
    )),
    ("size_help", re.compile(
        r"підібр\w*\s+розмір|який\s+розмір|size_help|зріст\s+і\s+ваг|"
        r"допомо(жи|жіть).{0,24}розмір",
        re.I,
    )),
    ("stock_ask", re.compile(
        r"є\s+в\s+наявност|чи\s+є\s+(?:розмір|мій)|залишок|(?<!\w)наявн|"
        r"чи\s+є\s+(?:розмір\s+)?(?:XS|S|M|L|XL|XXL|2XXL|2XL|3XXL|3XL|4XXL|4XL)\b|"
        r"є\s+(?:розмір\s+)?(?:XS|S|M|L|XL|XXL|2XXL|2XL|3XXL|3XL|4XXL|4XL)\b|"
        r"розмір\s+(?:XS|S|M|L|XL|XXL|2XXL|2XL|3XXL|3XL|4XXL|4XL)\b.{0,20}(?:є|маєте|наяв)",
        re.I,
    )),
    ("photo_ask", re.compile(
        r"\bфото\b|\bфотк\w*|\bфотку\b|скинь\s+фот|покажи\s+(?:як|фот)|"
        r"вигляд\w*\s+на\s+собі|можно\s+.*(фот|фото)|можна\s+.*(фот|фото)",
        re.I,
    )),
    ("order_start", re.compile(
        r"хочу\s+замовити|оформити|беру|куплю|давайте\s+замов|оформлюй",
        re.I,
    )),
    ("compare", re.compile(
        r"різниц|відрізн|чим.{0,20}відріз|що\s+краще|які.{0,16}кращ|"
        r"порівня|wolf.*bravo|bravo.*wolf|альф.*брав|брав.*альф|alpha.*bravo|bravo.*alpha",
        re.I,
    )),
    ("use_case", re.compile(
        r"на\s+зиму|зимов\w*|демисезон|на\s+кожн\w*\s+день|для\s+полювання|для\s+рибал|"
        r"для\s+військ|для\s+стрільб|водонепроник|вітрозахист|"
        r"утеплен\w*|тепл\w*\s+куртк|тепліш",
        re.I,
    )),
    ("faq_delivery", re.compile(
        r"доставк|новою?\s+пошт|укрпошт|ттн|скільки\s+йде|коли\s+прийде|поштомат|"
        r"безкоштовн\w*\s+достав|вартість\s+достав",
        re.I,
    )),
    ("faq_payment", re.compile(
        r"як\s+оплат|спосіб\s+оплат|післяплат|накладен|монобанк|картк\w*\s+оплат|"
        r"комісі\w*\s+(?:нп|нової)|apple\s*pay|google\s*pay|передоплат",
        re.I,
    )),
    ("faq_returns", re.compile(
        r"як\s+поверну|умови\s+поверн|обмін\w*\s+(?:мож|як)|14\s*дн|легке\s+поверн",
        re.I,
    )),
    ("faq_contacts", re.compile(
        r"графік|коли\s+працю|номер\s+телефон|ваш\s+телефон|контакти|instagram",
        re.I,
    )),
    ("faq_wholesale", re.compile(r"\bопт\b|гуртом|дропшип|співпрац|пошив", re.I)),
    ("faq_discount", re.compile(r"знижк|скидк|акці|промокод|силов|скок[оа]?\s*скид|скільки\s*зниж", re.I)),
)

_FAQ_SNIPPETS: dict[str, str] = {
    "faq_delivery": (
        "Доставляємо Новою поштою (відділення / поштомат / курʼєр) і Укрпоштою. "
        "НП орієнтовно 1–2 дні між містами, Укрпошта 4–7 р.д. "
        "Від 2000 грн — доставка безкоштовна (якщо немає іншої акції). "
        "Після відправки надішлемо ТТН сюди 📦"
    ),
    "faq_payment": (
        "Оплата: онлайн карткою / Monobank у чаті або післяплата на Новій пошті. "
        "Комісія НП за післяплату — 2% + 20 грн. "
        "Оберіть зручний спосіб, коли підтвердите замовлення 👌"
    ),
    "faq_returns": (
        "Обмін/повернення — протягом 14 днів, якщо річ не носили і збережено вигляд. "
        "Щоб оформити обмін: напишіть сюди прізвище і телефон з замовлення та який розмір потрібен. "
        "Річ поки не відправляйте — спочатку погодимо і підкажемо далі 👌 "
        "Брак або пошкодження в дорозі — надішліть фото сюди."
    ),
    "faq_contacts": (
        "Телефон / Viber / Telegram: +380 63 944 20 61. "
        "Графік: пн–пт 09:00–18:00. У директі відповідаємо і поза графіком по підбору й оформленню."
    ),
    "faq_wholesale": (
        "Опт, пошиття і співпраця — +380 63 944 20 61. "
        "Напишіть коротко запит сюди або на цей номер — передзвонимо 👌"
    ),
    "faq_discount": (
        "Знижку на конкретну модель називаємо лише якщо вона є в картці (стара ціна). "
        "Безкоштовна доставка — від 2000 грн. Напишіть модель — перевірю актуальну ціну."
    ),
}

_USE_CASE_HINTS: dict[str, str] = {
    "зим": "Для зими частіше дивляться softshell / утеплені куртки (WOLFHART, Bravo Softshell). Зріст і вага?",
    "демисезон": "На демісезон зручні softshell куртки. Напишіть зріст і вагу — підберу розмір 👌",
    "полюв": "Для поля/полювання зручні тактичні штани + softshell. Що першим — штани чи куртку?",
    "рибал": "Для рибалки зручні штани з міцної тканини + вітровка. Штани чи куртку дивимось?",
    "військ": "Для служби зазвичай штани + softshell. Напишіть зріст/вагу або категорію — покажу 2–3 варіанти.",
    "водонепрон": "Softshell тримає вітер і мряку. Напишіть модель або «куртка» — підберу.",
    "вітрозахист": "Вітрозахист — softshell. Зріст і вага — підберу розмір і варіанти 👌",
    "утепл": "Якщо треба тепліше — softshell / утеплені куртки. Зріст і вага?",
    "тепліш": "Якщо треба тепліше — softshell / утеплені куртки. Зріст і вага?",
    "тепл": "Якщо треба тепліше — softshell / утеплені куртки. Зріст і вага?",
    "кожн": "На щодень зручні штани Bravo/Alpha або softshell. Штани, куртка чи худі?",
}

def garment_kind(name: str) -> str | None:
    """pants | jacket | hoodie. Штани Softshell — це штани, не куртка."""
    n = (name or "").lower()
    if re.search(r"штан", n):
        return "pants"
    if re.search(r"худі|кофт|hoodie", n):
        return "hoodie"
    if re.search(r"куртк|wolf", n) or ("softshell" in n and "штан" not in n):
        return "jacket"
    return None


def complementary_offer(product_name: str) -> tuple[str, str] | None:
    """Категорія добору + фраза. Ніколи не пропонуємо штани до штанів."""
    kind = garment_kind(product_name)
    if kind == "pants":
        return (
            "куртка",
            "До штанів зручно додати softshell куртку — показати 2 варіанти під ваш розмір?",
        )
    if kind == "jacket":
        return (
            "штани",
            "До комплекту часто беруть штани — показати 2 варіанти під ваш розмір?",
        )
    if kind == "hoodie":
        return (
            "куртка",
            "Худі добре сідає під softshell — цікавить куртка зверху?",
        )
    return None

_PRODUCTISH = re.compile(
    r"штани|куртк|худі|кофт|wolf|bravo|delta|alpha|charlie|зулу|softshell|"
    r"поло|жилет|кітель|cat_|вольф",
    re.I,
)

_SALES_MIX = re.compile(
    r"наявн|розмір|зріст|ваг\w*|цін|скільки|грн|фото|замов|бер(у|емо)|куплю|"
    r"штани|куртк|худі|wolf|bravo|delta|alpha|модель",
    re.I,
)


def classify_intent(text: str) -> str | None:
    t = (text or "").strip()
    if not t:
        return None
    for name, rx in _INTENTS:
        if rx.search(t):
            return name
    return None


# Обмін / не той розмір після отримання — не icebreaker «кидайте см і кг»
_EXCHANGE_SIZE = re.compile(
    r"(?<!\w)(?:обмін|обмен|оомен|обміня|обменя)\w*"
    r"|оформит\w*\s+(?:обмін|обмен|оомен)"
    r"|нужен\w*\s+(?:обмін|обмен|оомен)|потріб\w*\s+(?:обмін|обмен)"
    r"|не\s+угадал\w*\s+с\s+размер"
    r"|не\s+(?:вгадал|вгадали|підійш|підійде|підходить|сів|села)\w*.{0,24}размер"
    r"|размер\w*.{0,24}не\s+(?:підій|угад|вгад|сів)"
    r"|не\s+той\s+розмір|не\s+той\s+размер"
    r"|прислав\w*.{0,40}размер|прислал\w*.{0,40}размер"
    r"|ви\s+мені\s+присл|вы\s+мне\s+присл"
    r"|потріб\w*\s+розмір\s+більш|нужен\s+размер\s+больш"
    r"|розмір\s+більш\w*|размер\s+больш\w*"
    r"|мал(?:ий|а|о|еньк)\w*\s+размер|размер\w*\s+мал"
    r"|велик\w*\s+размер|размер\w*\s+велик",
    re.I,
)
_EXCHANGE_HOWTO = re.compile(
    r"как\s+(?:это\s+|именно\s+)?сделать|як\s+(?:це\s+|саме\s+)?зробити|"
    r"что\s+(?:мне\s+|я\s+)?(?:долж\w*|делат)|що\s+(?:мені\s+)?(?:роб|потріб)|"
    r"что\s+дальше|що\s+далі|как\s+(?:дальше|далее)|як\s+далі|"
    r"как\s+(?:оформит\w*\s+)?(?:обмін|обмен)|як\s+(?:оформит\w*\s+)?обмін|"
    r"что\s+я\s+должна\s+сделать|що\s+я\s+маю\s+зробити",
    re.I,
)
# Латиниця + кирилиця + описки (2xxl, хххл…)
_SIZE_LETTER = (
    r"7XXL|7XL|6XXL|6XL|5XXL|5XL|4XXL|4XL|3XXL|3XL|2XXL|2XL|XXXXL|XXXL|XXL|XL|XS|"
    r"[SМмSs]|[MМм]|[LЛл]|[ХX]{1,5}[ЛLл]|[2-7][ХX]{1,5}[ЛLл]?"
)
_EXCHANGE_TARGET = re.compile(
    r"(?:обмін|обмен|оомен|обміня\w*|обменя\w*).{0,48}?"
    r"(?:на\s+)?(?:розмір|размер)?\s*(?P<s>" + _SIZE_LETTER + r")\b"
    r"|(?:на\s+(?:розмір|размер)\s+)(?P<s2>" + _SIZE_LETTER + r")\b",
    re.I,
)
_POST_ORDER_OPENER = re.compile(
    r"(?:заказывала|замовляла|заказывали|замовляли|замовляв|заказывал)\w*"
    r".{0,40}(?:у\s+вас|у\s+вас|у\s+Вас|у\s+вас)"
    r"|(?:заказывала|замовляла|заказывал|замовляв)\w*.{0,20}"
    r"(?:костюм|куртк|штани|штан|худі|кофт|комплект)",
    re.I,
)
_SIZE_TOO_SMALL = re.compile(
    r"нужен\s+размер\s+больш|потріб\w*\s+розмір\s+більш|"
    r"размер\s+больш|розмір\s+більш|"
    r"(?:буд\w*|будет|буде|кажется|здаєтьс\w*|думаю|можливо).{0,24}"
    r"(?:мал|тісн|тесен|маловат)|"
    r"мал(?:ий|а|о|еньк|оват)\w*|тісн|тесен|маловат",
    re.I,
)
_SIZE_TOO_BIG = re.compile(
    r"нужен\s+размер\s+менш|потріб\w*\s+розмір\s+менш|"
    r"размер\s+менш|розмір\s+менш|"
    r"(?:буд\w*|будет|буде|кажется|здаєтьс\w*|думаю|можливо).{0,24}"
    r"(?:велик|больш(?:ая|ой|ое|ие|им)?|свободн|завелик)|"
    r"велик\w*|завелик\w*|великоват|большоват|"
    r"больш(?:ая|ой|ое|ие|им)\b|свободн",
    re.I,
)
_RECEIVED_LETTER = re.compile(
    r"(?:размер|розмір)\s*[:=]?\s*"
    r"(7XXL|7XL|6XXL|6XL|5XXL|5XL|4XXL|4XL|3XXL|3XL|2XXL|2XL|XXXXL|XXXL|XXL|XL|XS|S|M|L|"
    r"[ХX]{1,5}[ЛL]|[2-7][ХX]{1,5}[ЛL]?)\b"
    r"|(?:прислав|прислал|отправлен|відправл)\w*.{0,30}\b"
    r"(7XXL|7XL|6XXL|6XL|5XXL|5XL|4XXL|4XL|3XXL|3XL|2XXL|2XL|XXXXL|XXXL|XXL|XL|XS|S|M|L|"
    r"[ХX]{1,5}[ЛL]|[2-7][ХX]{1,5}[ЛL]?)\b",
    re.I,
)


def is_size_exchange(text: str) -> bool:
    """Клієнт про обмін / не вгадали розмір / прислали L — потрібен більший."""
    t = (text or "").strip()
    if not t:
        return False
    return bool(_EXCHANGE_SIZE.search(t))


def is_exchange_howto_ask(text: str) -> bool:
    """«Как это сделать?» / «что я должна сделать?» під обмін."""
    return bool(_EXCHANGE_HOWTO.search(text or ""))


def is_post_order_opener(text: str) -> bool:
    """«Заказывала у вас костюм» — не новий продаж і не icebreaker замірів."""
    return bool(_POST_ORDER_OPENER.search(text or ""))


def received_size_letter(text: str) -> str | None:
    from . import inventory

    m = _RECEIVED_LETTER.search(text or "")
    if not m:
        return None
    raw = m.group(1) or m.group(2)
    return inventory.normalize_size(raw)


def exchange_target_size(text: str) -> str | None:
    """Явний цільовий розмір: «обмен на размер М»."""
    from . import inventory

    m = _EXCHANGE_TARGET.search(text or "")
    if not m:
        return None
    raw = m.group("s") or m.group("s2")
    return inventory.normalize_size(raw)


def exchange_size_direction(text: str) -> str | None:
    """'up' | 'down' | None — куди зрушити від отриманого розміру."""
    t = text or ""
    if _SIZE_TOO_SMALL.search(t):
        return "up"
    if _SIZE_TOO_BIG.search(t):
        return "down"
    return None


def size_fit_feedback(
    text: str,
    *,
    current_size: str | None = None,
) -> dict | None:
    """До замовлення: «XL буде великий» / «L малий» → зсунути на розмір, не підтверджувати той самий."""
    from . import inventory, sizing

    t = (text or "").strip()
    if not t:
        return None
    direction = exchange_size_direction(t)
    if not direction:
        return None
    # Не плутати з «мені потрібен більший розмір 64» / OOR-питаннями без поточної літери
    mentioned = inventory.extract_size(t)
    from_size = mentioned or inventory.normalize_size(current_size)
    if not from_size:
        return None
    to_size = (
        sizing.next_size_down(from_size)
        if direction == "down"
        else sizing.next_size_up(from_size)
    )
    if not to_size:
        return {
            "direction": direction,
            "from_size": from_size,
            "to_size": None,
            "edge": True,
        }
    return {
        "direction": direction,
        "from_size": from_size,
        "to_size": to_size,
        "edge": False,
    }


def is_pure_faq(text: str) -> bool:
    """FAQ без товарного / sales-міксу — можна відповісти шаблоном."""
    intent = classify_intent(text)
    if not intent or not intent.startswith("faq_"):
        return False
    if intent == "faq_wholesale":
        return False
    t = text or ""
    if _PRODUCTISH.search(t):
        return False
    if re.search(r"брак|пошкодж|не\s+той\s+товар|хочу\s+повернути\s+замов", t, re.I):
        return False
    # «Скільки йде доставка і чи є M» — не чистий FAQ
    if intent == "faq_delivery" and re.search(r"наявн|розмір|\b[msxl]{1,3}\b|зріст|ваг", t, re.I):
        return False
    if intent == "faq_payment" and re.search(r"замов|оформ|бер(у|емо)|товар|модель", t, re.I):
        return False
    if intent == "faq_discount" and _PRODUCTISH.search(t):
        return False
    # Довге повідомлення з кількома темами — краще LLM
    if len(t) > 160 and _SALES_MIX.search(t):
        return False
    return True


def faq_reply(text: str) -> str | None:
    intent = classify_intent(text)
    if not intent or not is_pure_faq(text):
        return None
    canned = _FAQ_SNIPPETS.get(intent)
    if canned:
        return canned
    articles = knowledge.search(text, 1)
    if not articles:
        return None
    body = (articles[0].get("body") or "").strip()
    parts = re.split(r"(?<=[.!?])\s+", body)
    return " ".join(parts[:2]).strip()[:420] or None


_COMPARE_TOKENS = (
    ("wolfhart", re.compile(r"wolfhart|вольфхарт|вольф", re.I)),
    ("alpha softshell", re.compile(r"alpha\s*soft|альфа\s*soft", re.I)),
    ("bravo softshell", re.compile(r"bravo\s*soft|браво\s*soft", re.I)),
    ("softshell", re.compile(r"(?<!alpha\s)(?<!bravo\s)(?<!альфа\s)(?<!браво\s)softshell|софтшел", re.I)),
    ("bravo", re.compile(r"\bbravo\b|\bбраво\b", re.I)),
    ("alpha", re.compile(r"\balpha\b|\bальф\w*\b", re.I)),
    ("delta", re.compile(r"\bdelta\b|\bдельт\w*\b", re.I)),
    ("zulu", re.compile(r"\bzulu\b|\bзулу\b", re.I)),
    ("charlie", re.compile(r"charlie|чарлі", re.I)),
)


def compare_reply(text: str) -> str | None:
    """Коротке порівняння 2 моделей з каталогу (ціна + 1–2 відмінності) без LLM."""
    if classify_intent(text) != "compare":
        return None
    from . import inventory

    found_queries: list[str] = []
    for label, rx in _COMPARE_TOKENS:
        if rx.search(text or "") and label not in found_queries:
            found_queries.append(label)
        if len(found_queries) >= 2:
            break
    if len(found_queries) < 2:
        # «чим відрізняється X від Y» без відомих токенів — лишаємо LLM
        return None
    cards = []
    for q in found_queries[:2]:
        rows = (inventory.resolve_products(q, limit=5).get("products") or [])
        pick = inventory.pick_best_product(q, rows) if rows else None
        if pick:
            cards.append(pick)
    if len(cards) < 2:
        return None
    a, b = cards[0], cards[1]
    lines = []
    for p in (a, b):
        price = p.get("price")
        price_bit = f" — {price} грн" if price else ""
        fabric = p.get("fabric") or ""
        sizes_raw = p.get("sizes_in_stock") or []
        size_labels = []
        for s in sizes_raw[:6]:
            if isinstance(s, dict):
                label = s.get("size") or s.get("label")
                if label:
                    size_labels.append(str(label))
            elif s:
                size_labels.append(str(s))
        size_bit = f", розміри: {', '.join(size_labels)}" if size_labels else ""
        hint = ""
        nm = (p.get("name") or "").lower()
        if "wolf" in nm:
            hint = " — тепліша / зимова"
        elif "softshell" in nm or "bravo" in nm:
            hint = " — легша / демісезон"
        lines.append(f"• {p.get('name')}{price_bit}{hint}{size_bit}" + (f". {fabric}" if fabric else ""))
    lines.append("Яку дивимось далі — напишіть модель або зріст і вагу 👌")
    return "\n".join(lines)


def use_case_reply(text: str) -> str | None:
    intent = classify_intent(text)
    if intent != "use_case":
        return None
    # Не перебивати, якщо вже є модель / замовлення / наявність
    if _PRODUCTISH.search(text or ""):
        return None
    if re.search(r"наявн|цін|скільки|замов|бер(у|емо)|фото", text or "", re.I):
        return None
    low = (text or "").lower()
    for key, phrase in _USE_CASE_HINTS.items():
        if key in low:
            return phrase
    return "Підкажу під задачу 👌 Зріст і вага — і штани, куртка чи худі?"


def order_stage(draft: dict | None) -> str:
    """Поточна стадія воронки за чернеткою."""
    d = draft or {}
    if d.get("payment_notified") or d.get("payment_status") or d.get("order_thanks_sent"):
        return STAGE_DONE
    items = d.get("items") or []
    has_sized_item = any(
        isinstance(it, dict) and it.get("product_id") and it.get("size")
        for it in items
    )
    from . import assist as _assist
    has_contact = bool(
        d.get("phone")
        and d.get("name")
        and not _assist.is_bad_recipient_name(d.get("name"))
    )
    has_delivery = bool(d.get("delivery_raw") or d.get("city_ref") or d.get("warehouse_ref"))
    if has_sized_item and has_contact and has_delivery:
        if d.get("order_confirmed"):
            return STAGE_PAY
        return STAGE_CONFIRM
    if has_sized_item and has_contact and not has_delivery:
        return STAGE_CONTACTS
    if has_sized_item and d.get("stock_ok"):
        return STAGE_CONTACTS
    if has_sized_item:
        return STAGE_STOCK
    if d.get("interest_product_id") or d.get("interest_product_name"):
        return STAGE_PRODUCT
    if d.get("fit_size"):
        return STAGE_FIT
    if d.get("interest_category") or d.get("shown_products"):
        return STAGE_DISCOVER
    return STAGE_DISCOVER


def stage_hint(draft: dict | None) -> str:
    stage = order_stage(draft)
    d = draft or {}
    size = d.get("fit_size")
    if stage == STAGE_DONE:
        return "Замовлення вже в роботі / оплата створена. Коротко підтвердь статус, не проси дані знову."
    if stage == STAGE_PAY:
        return (
            "Замовлення підтверджено. НЕ проси зріст. Кнопки PAY_FULL / PAY_COD "
            "або create_payment після вибору."
        )
    if stage == STAGE_CONFIRM:
        return (
            "Є товар, розмір і контакти. Коротко повтори замовлення і кнопки "
            "Так/Змінити (ORDER_CONFIRM_*). НЕ шли PAY_* поки немає Так."
        )
    if stage == STAGE_CONTACTS:
        product = ""
        items = d.get("items") or []
        if items and isinstance(items[0], dict):
            product = items[0].get("name") or ""
            size = items[0].get("size") or size
        bit = f"{product}, розмір {size}" if product and size else (product or size or "товар")
        return f"Товар обрано ({bit}). Проси лише ПІБ, телефон, місто і відділення НП одним повідомленням."
    if stage == STAGE_STOCK:
        return "Товар у чернетці з розміром — перед обіцянкою check_stock. Якщо can_order — проси контакти."
    if stage == STAGE_PRODUCT:
        return (
            f"Клієнт дивиться {d.get('interest_product_name') or 'модель'}. "
            + ("Розмір є — check_stock і далі оформлення. " if size else "Немає розміру — попроси зріст і вагу. ")
            + "Фото — лише якщо просять або порівнюють."
        )
    if stage == STAGE_FIT:
        return (
            f"Розмір уже {size}. НЕ питай заміри знову. Уточни категорію CAT_* або конкретну модель, "
            "покажи 2–3 варіанти з наявністю."
        )
    return (
        "Стадія підбору. Уточни категорію або модель, за потреби зріст/вагу. "
        "Не save_draft і не проси ПІБ без товару."
    )


def order_recap(draft: dict | None, history: list[dict] | None = None) -> str:
    from . import assist, draft_ops

    # Recap завжди на самовідновленій чернетці (не маскувати баги лише в тексті)
    d = draft_ops.reconcile_draft(draft or {}, history or [])
    items = d.get("items") or []
    lines = ["Перевіримо замовлення:"]
    if items and isinstance(items[0], dict):
        it = items[0]
        size = d.get("fit_size") or it.get("size") or "?"
        price = it.get("price")
        price_bit = f" — {price} грн" if price else ""
        lines.append(f"• {it.get('name') or 'товар'}, розмір {size}{price_bit}")
    name = d.get("name")
    delivery = (d.get("delivery_raw") or "").strip()
    if assist.is_bad_recipient_name(name) and delivery:
        fixed = assist.extract_recipient_name(delivery)
        if fixed:
            name = fixed
    phone = d.get("phone") or (assist.extract_phone(delivery) if delivery else None)
    if name and not assist.is_bad_recipient_name(name):
        lines.append(f"• Отримувач: {name}")
    if phone:
        lines.append(f"• Тел: {phone}")
    if delivery:
        # Не дублювати ПІБ/тел у доставці (і з переносами, і з комами в одному рядку)
        short = delivery
        parts = []
        for chunk in re.split(r"[\n;]+|,", short):
            ln = chunk.strip(" .")
            if not ln:
                continue
            if name and name.lower() in ln.lower():
                # «ПІБ, 066…, м. Херсон…» — витягнути хвіст після імені
                rest = ln
                idx = rest.lower().find(name.lower())
                if idx >= 0:
                    rest = (rest[:idx] + rest[idx + len(name):]).strip(" ,;")
                ln = rest
                if not ln:
                    continue
            if phone:
                digits = re.sub(r"\D", "", phone)[-9:]
                if digits and digits in re.sub(r"\D", "", ln):
                    ln = re.sub(
                        r"(?:\+?38)?0?\d{9,12}",
                        "",
                        ln,
                    ).strip(" ,;")
                    if not ln:
                        continue
            parts.append(ln)
        short = ", ".join(parts) if parts else ""
        if short:
            lines.append(f"• Доставка: {short[:120]}")
    lines.append("Все вірно?")
    return "\n".join(lines)


def cross_sell_nudge(draft: dict | None) -> str | None:
    d = draft or {}
    if d.get("cross_sell_offered") or d.get("payment_notified"):
        return None
    items = d.get("items") or []
    if len(items) != 1 or not isinstance(items[0], dict):
        return None
    name = items[0].get("name") or ""
    offer = complementary_offer(name)
    return offer[1] if offer else None


def mark_cross_sell_offered(draft: dict) -> dict:
    draft = dict(draft or {})
    draft["cross_sell_offered"] = True
    return draft


def complementary_query(product_name: str) -> str | None:
    offer = complementary_offer(product_name)
    return offer[0] if offer else None


def next_action_buttons(draft: dict | None) -> dict[str, Any]:
    stage = order_stage(draft)
    if stage == STAGE_PAY and (draft or {}).get("items"):
        return {
            "buttons": [
                {"type": "postback", "title": "Онлайн оплата", "payload": "PAY_FULL"},
                {"type": "postback", "title": "Післяплата", "payload": "PAY_COD"},
            ]
        }
    if stage == STAGE_CONFIRM and (draft or {}).get("items"):
        return {
            "quick_replies": [
                {"title": "Так ✅", "payload": "ORDER_CONFIRM_YES"},
                {"title": "Змінити", "payload": "ORDER_CONFIRM_EDIT"},
            ]
        }
    if stage in (STAGE_DISCOVER, STAGE_FIT) and not (draft or {}).get("items"):
        return {"quick_replies": style.PRODUCT_QUICK}
    return {}


def greeting_reply(name: str = "Максим") -> str:
    return (
        f"Вітаю 👋 Я {name}, 13pm. "
        "Підкажу модель, розмір і наявність — або одразу оформлю відправку. Що шукаєте?"
    )


_TRACKING_ASK = re.compile(
    r"де\s+посилк|де\s+замовлен|статус|трек|ттн|накладн|коли\s+прийде|"
    r"коли\s+буде|коли\s+приблизно|скільки\s+йде|відстеж|tracking|де\s+моя",
    re.I,
)
_NEW_ORDER_AFTER = re.compile(
    r"ще\s+(одн|раз|хочу)|інш(у|ий|е)\s+(модель|куртк|штан|худі)|"
    r"хочу\s+замовити\s+ще|новий\s+заказ|ще\s+замов|"
    r"давайте\s+з|беру\s+|липуч|велкро|velcro|з\s+липуч",
    re.I,
)
_SIZE_SKIP = re.compile(
    r"не\s+потрібн|не\s+треба|не\s+надо|"
    r"знаю\s+розмір|впевнен\w*\s+у\s+розмір|певн\w*\s+у\s+розмір|"
    r"в\s+певн\w*\s+у\s+розмір|свій\s+розмір\s+знаю|"
    r"беру\s+[smlx]\b",
    re.I,
)


def is_size_skip(text: str) -> bool:
    """Клієнт відмовляється від підбору за зростом/вагою — знає розмір.

    Не плутати з «Розмір 56 (xxl)» / «розмір M» — там уже є вибір.
    """
    t = (text or "").strip()
    if not t or len(t) > 160:
        return False
    from . import inventory

    # Уже назвав літеру / UA+літеру — це вибір, не skip
    if inventory.extract_size_preference(t) or inventory.extract_size(t):
        return False
    if re.search(r"(?:розмір|размер)\s*(?:[:=\-]?\s*)?(?:4[4-9]|5[0-9]|6[0-6])\b", t, re.I):
        return False
    return bool(_SIZE_SKIP.search(t))


def is_new_order_intent(text: str) -> bool:
    return bool(_NEW_ORDER_AFTER.search(text or ""))


def post_shipment_intent(text: str) -> str:
    """Після ТТН: soft_ack | tracking | new_order | faq | other."""
    t = (text or "").strip()
    if not t:
        return "other"
    from . import humanize
    if humanize.is_soft_ack(t):
        return "soft_ack"
    if _TRACKING_ASK.search(t):
        return "tracking"
    if _NEW_ORDER_AFTER.search(t):
        return "new_order"
    intent = classify_intent(t)
    if intent and intent.startswith("faq_"):
        return "faq"
    if intent in ("greeting",):
        return "soft_ack"
    return "other"


def post_shipment_reply(text: str, draft: dict | None) -> dict | None:
    """Відповідь після відправки: по контексту, без продажів каталогу."""
    kind = post_shipment_intent(text)
    d = draft or {}
    ttn = (d.get("ttn") or "").strip()
    if kind == "soft_ack":
        return {
            "send": style.PHRASES.get("shipped_ack")
            or "Дякуємо 👌 Якщо щось по посилках — пишіть.",
            "kind": kind,
        }
    if kind == "tracking":
        eta = "Зазвичай Нова пошта 1–2 дні між містами."
        if ttn:
            body = (style.PHRASES.get("shipped_tracking") or "ТТН: {ttn}").format(ttn=ttn)
            if re.search(r"коли|скільки\s+йде|приблизно", text or "", re.I):
                body = f"{eta}\n{body}"
            return {
                "send": body,
                "kind": kind,
                "buttons": [{
                    "type": "web_url",
                    "title": "Відстежити",
                    "url": f"https://novaposhta.ua/tracking/{ttn}",
                }],
            }
        return {
            "send": (
                f"{eta} "
                + (
                    style.PHRASES.get("shipped_tracking_no_ttn")
                    or "Посилка вже відправлена 📦 ТТН має бути в повідомленні вище."
                )
            ),
            "kind": kind,
        }
    if kind == "new_order":
        named = None
        low = (text or "").lower()
        if re.search(r"курт", low):
            named = "куртку"
        elif re.search(r"штан", low):
            named = "штани"
        elif re.search(r"худі|кофт", low):
            named = "худі"
        if named:
            size = (d.get("fit_size") or "").strip()
            if size:
                body = f"Звісно 👌 Дивимось {named}, розмір {size} уже є. Яку модель — напишіть назву."
            else:
                body = f"Звісно 👌 Дивимось {named}. Напишіть зріст і вагу — підберу розмір."
            return {"send": body, "kind": kind, "allow_sales": True}
        return {
            "send": style.PHRASES.get("shipped_new_order")
            or "Звісно 👌 Що підібрати далі — штани, куртку чи худі?",
            "kind": kind,
            "quick_replies": style.PRODUCT_QUICK,
            "allow_sales": True,
        }
    if kind == "faq":
        body = faq_reply(text)
        if body:
            return {"send": body, "kind": kind}
    return None


def should_followup(draft: dict | None) -> bool:
    """Follow-up лише коли вже майже оформлення — не спамити «актуально» на підборі."""
    d = draft or {}
    if d.get("out_of_range_notified") or d.get("stock_ok") is False:
        return False
    if d.get("meta_asked_size") and not d.get("fit_size") and not d.get("height_cm"):
        return False  # чекаємо заміри — не пінгувати
    if d.get("ttn") or d.get("shipment_by_manager") or d.get("pause_sales"):
        return False
    if d.get("needs_np_manual"):
        return False
    stage = order_stage(d)
    # Контакти вже повні (ПІБ+тел+НП) — не просити їх знову follow-up'ом
    from . import assist as _assist
    if (
        d.get("phone")
        and d.get("name")
        and not _assist.is_bad_recipient_name(d.get("name"))
        and (d.get("delivery_raw") or d.get("city_ref"))
        and stage in (STAGE_CONFIRM, STAGE_PAY, STAGE_DONE)
    ):
        return False
    # Лише коли вже є товар+розмір і чекаємо контакти/підтвердження/оплату
    if stage in (STAGE_CONTACTS, STAGE_CONFIRM, STAGE_PAY):
        return True
    return bool(d.get("items") and d.get("fit_size") and not d.get("phone"))


def enrich_system_retail_block(draft: dict | None) -> str:
    return (
        "Патерни fashion-retail:\n"
        f"- Стадія воронки: {order_stage(draft)}.\n"
        f"- Далі: {stage_hint(draft)}\n"
        "- Один фокус на повідомлення: підбір АБО наявність АБО оформлення.\n"
        "- Порівняння: 1–2 відмінності + ціна + чи є розмір клієнта.\n"
        "- Фото лише коли просять або порівнюють — не після кожного CAT_*.\n"
        "- FAQ — коротко з бази. Не вигадуй цифри.\n"
        "- «Є в наявності» лише після check_stock can_order=true.\n"
        "- Пост із моделлю = товар обраний; питай зріст/вагу, не «штани чи худі?».\n"
        "- Спілкуйся як людина в директі: коротко, без повторів і без «ти».\n"
        "- Після зріст/ваги — спочатку подяка, потім розмір/наявність/одне питання далі."
    )
