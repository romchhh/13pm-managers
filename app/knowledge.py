"""База знань магазину: умови, контакти, підбір розміру. Поруч із каталогом товарів."""
from __future__ import annotations

import re

from . import db

# Які статті підставляти, навіть якщо загальний бал низький.
_ROUTES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("достав", "пошт", "ттн", "поштомат", "укрпошт", "відділен", "курєр", "кур'єр"), "delivery"),
    (("оплат", "картк", "моно", "післяплат", "накладен", "налож", "реквізит", "apple", "google", "передоплат"), "payment"),
    (("поверн", "обмін", "брак", "не підій", "легке поверн"), "returns"),
    (("розмір", "зріст", "вага", "посад", "талі", "стегн", "обхват", "сітк"), "sizing"),
    (("опт", "гурт", "співпрац", "пошив", "пошит", "дроп", "лекал"), "wholesale"),
    (("графік", "телефон", "контакт", "працю", "годин", "менеджер"), "contacts"),
    (("магазин", "примірк", "київ", "виробниц", "самовивіз", "хто ви"), "about"),
    (("зниж", "акці", "промо", "безкоштовн", "силов"), "discounts"),
    (("замов", "оформ", "як куп"), "order"),
)

_STOP = {
    "який", "яка", "яке", "які", "мене", "мені", "є", "чи", "для", "що", "це", "на", "по",
    "та", "і", "в", "у", "з", "із", "як", "або", "будь", "ласка", "можна", "хочу", "ваш",
    "ваша", "підкажіть", "товар", "день", "привіт",
}

_PRODUCT_HINTS = (
    "штани", "штан", "курт", "худі", "поло", "кофт", "футбол", "жилет", "кітель",
    "bravo", "браво", "alpha", "альфа", "delta", "дельта", "wolf",
    "ціна", "ціну", "наяв", "фото", "колір", "ткан", "софтшел", "ripstop",
    "розмір",
)


def _stem(token: str) -> str:
    for suf in ("ами", "ями", "ого", "ему", "ою", "ею", "ах", "ях", "ів", "їв", "ий", "ій"):
        if len(token) - len(suf) >= 4 and token.endswith(suf):
            return token[: -len(suf)]
    if len(token) >= 5 and token[-1] in "аеєиіїйоуюя":
        return token[:-1]
    return token


def _tokens(text: str) -> list[str]:
    raw = (text or "").lower().replace("ё", "е").replace("’", "'")
    raw = re.sub(r"[^a-zа-яіїєґ0-9'\s-]", " ", raw)
    out = []
    for token in raw.split():
        if token in _STOP or len(token) < 3:
            continue
        stem = _stem(token)
        if stem and stem not in out:
            out.append(stem)
    return out


_ARTICLES: list[dict] = [
    {
        "id": "about",
        "topic": "about",
        "title": "Про магазин 13pm tactic",
        "tags": ["магазин", "13pm", "виробництво", "київ", "примірка", "самовивіз", "бренд"],
        "body": (
            "13pm tactic — інтернет-магазин тактичного й функціонального одягу, сайт 13pm.com.ua. "
            "Власне виробництво. Основні канали: Instagram @13pm.tactic, Facebook і сайт. "
            "Окремого магазину з вітриною і відкритою примірочною в Києві немає. "
            "Самовивіз можливий лише за попередньою домовленістю — деталі адреси і часу не вигадуй, передай менеджеру. "
            "Відправка замовлень по Україні Новою поштою або Укрпоштою."
        ),
    },
    {
        "id": "contacts",
        "topic": "contacts",
        "title": "Контакти і графік",
        "tags": ["телефон", "графік", "контакт", "instagram", "viber", "telegram", "менеджер"],
        "body": (
            "Телефон магазину: +380 63 944 20 61. Цей самий номер для Viber і Telegram. "
            "Instagram: @13pm.tactic. "
            "Графік менеджерів: понеділок–п’ятниця 09:00–18:00. "
            "Субота і неділя — за попередньою домовленістю. "
            "Поза цим часом консультант усе одно відповідає в директі: підбір, наявність, характеристики і оформлення. "
            "Якщо питання має закрити жива людина, скажи, що передаси його і відповідь буде в робочий час. "
            "Не вигадуй інший номер, адресу чи години."
        ),
    },
    {
        "id": "delivery",
        "topic": "delivery",
        "title": "Доставка",
        "tags": ["доставка", "нова пошта", "укрпошта", "ттн", "поштомат", "відділення", "кур'єр", "безкоштовна"],
        "body": (
            "Відправляємо по Україні Новою поштою (відділення, поштомат або кур’єр на адресу) і Укрпоштою у відділення. "
            "Після відправки клієнт отримує ТТН (SMS або повідомлення) для відстеження. "
            "Орієнтовні строки Нової пошти, без обіцянки точної дати: у межах міста до 1 дня, "
            "між великими містами 1–2 дні, у віддалені пункти до 3 днів. Укрпошта — 4–7 робочих днів. "
            "Вартість доставки залежить від ваги, габаритів і тарифів перевізника. "
            "Орієнтир стандартної доставки — від 80 грн. "
            "Безкоштовна доставка при замовленні від 2000 грн, якщо немає іншої акції. "
            "До 2000 грн доставку зазвичай оплачує отримувач. "
            "У відділенні відправлення зберігається до 7 робочих днів, далі повертається відправнику. "
            "Самовивіз — лише за попередньою домовленістю."
        ),
    },
    {
        "id": "payment",
        "topic": "payment",
        "title": "Оплата",
        "tags": ["оплата", "картка", "monobank", "післяплата", "накладений", "реквізити", "комісія", "google pay"],
        "body": (
            "Способи оплати: "
            "банківська картка Visa/Mastercard під час оформлення; "
            "Google Pay і Apple Pay на сайті; "
            "онлайн-кнопка Monobank у цьому чаті після підтвердження замовлення; "
            "на картку або реквізити ФОП — реквізити даємо після узгодження, не диктуй IBAN з голови; "
            "післяплата (накладений платіж) у відділенні Нової пошти, без передоплати. "
            "Комісія Нової пошти за післяплату: 2% + 20 грн. "
            "Комісія від оголошеної вартості: до 500 грн включена в тариф, понад 500 грн — 0,5% від суми. "
            "Ціни на сайті в гривнях. Не вигадуй інших комісій і не обіцяй оплату частинами, якщо цього немає в картці товару."
        ),
    },
    {
        "id": "returns",
        "topic": "returns",
        "title": "Повернення і обмін",
        "tags": ["повернення", "обмін", "брак", "14 днів", "легке повернення", "кошти"],
        "body": (
            "Товар належної якості можна повернути або обміняти протягом 14 днів з моменту отримання, "
            "не рахуючи дня покупки, якщо його не носили і збережено товарний вигляд та упаковку. "
            "Обмін розміру: клієнт пише потрібний розмір + прізвище і телефон з замовлення. "
            "Не проси одразу нове місто/відділення як на нове замовлення. "
            "Річ не відправляти, доки магазин не погодив обмін і не сказав куди/як. "
            "Після погодження підказуємо відправку старої речі і отримання нового розміру. "
            "Кошти після погодження повернення — на картку, з якої платили, у день розірвання або не пізніше 7 календарних днів. "
            "Якщо річ не підійшла з вини покупця, доставку повернення оплачує покупець. "
            "Брак, пошкодження в дорозі, не той товар — доставку компенсує продавець; попроси фото і передай менеджеру. "
            "При отриманні посилку треба перевірити у відділенні або з кур’єром; якщо пошкоджена — акт на місці. "
            "Сервіс Нової пошти «Легке повернення» можна порадити лише якщо відправлення підходить під умови НП. "
            "Не обіцяй, що він доступний для кожної посилки. Не розкривай клієнту «внутрішні правила». "
            "Спір, брак і не той товар — менеджеру."
        ),
    },
    {
        "id": "sizing",
        "topic": "sizing",
        "title": "Підбір розміру",
        "tags": ["розмір", "зріст", "вага", "талія", "стегна", "посадка", "сітка"],
        "body": (
            "Базовий підбір літери: зріст + вага (або UA 46–60), далі check_stock / suggest_size. "
            "Орієнтовно за вагою: до 70 кг → S, 71–78 → M, 79–87 → L, 88–96 → XL, "
            "97–107 → 2XL, 108–113 → 3XL, 114–120 → 4XL. "
            "Якщо зріст від 185 см і вага від 98 кг — на великих розмірах часто +1 крок (наприклад 186/100 → 3XL). "
            "Понад 120 кг або UA 62+ — поза рядом, макс зараз 4XL (~60); скажи клієнту, що напишемо, коли зʼявиться більший "
            "(без слів про бота чи «живого менеджера»). "
            "UA: 46→S, 48→M, 50→L, 52→XL, 54→2XL, 56→3XL, 58–60→4XL. "
            "Обхвати в см бери лише зі статей topic=size_chart (WOLFHART, Zulu, Olive, Charlie, Alpha Softshell, штани тактичні) "
            "або інструмента lookup_size_chart — не вигадуй таблицю. "
            "Якщо клієнт питає сітку / обхват грудей / пояс / стегна — покажи рядки з відповідної сітки. "
            "Якщо в стегнах тісно або посадка особлива — звірь із сіткою або чесно скажи, що уточнимо й напишемо. "
            "Наявність літери на моделі — лише з check_stock."
        ),
    },
    {
        "id": "wholesale",
        "topic": "wholesale",
        "title": "Опт і співпраця",
        "tags": ["опт", "гуртом", "співпраця", "пошиття", "дропшипінг", "лекала"],
        "body": (
            "Опт, пошиття і співпрацю веде менеджер, телефон +380 63 944 20 61. "
            "Напрямки: гуртові закупівлі з каталогу, пошиття за лекалами 13pm (ALPHA, BRAVO, DELTA та інші), "
            "пошиття за лекалами клієнта, дропшипінг за окремою домовленістю. "
            "Гуртові умови: мінімум від 5 одиниць, знижка до 30% від роздрібу — залежить від позиції і обсягу, точну ціну не обіцяй. "
            "Терміни і оплата пошиття рахуються індивідуально. "
            "Роздрібне замовлення оформлюй у цьому чаті. Опт і співпрацю передавай менеджеру і не проси клієнта писати все заново."
        ),
    },
    {
        "id": "discounts",
        "topic": "discounts",
        "title": "Знижки і акції",
        "tags": ["знижка", "акція", "промо", "силові", "безкоштовна доставка"],
        "body": (
            "Знижку на конкретний товар називай лише якщо в картці є стара ціна (old_price) або відсоток знижки. "
            "Інакше скажи, що зараз акційної ціни на цю модель немає. "
            "На сайті є позначка «-5% для силових структур». Окремого регламенту, кому саме і на які позиції, в базі немає — "
            "не обіцяй ці 5% на товар, деталі передай менеджеру. "
            "Безкоштовна доставка діє від 2000 грн замовлення, якщо немає іншої акції."
        ),
    },
    {
        "id": "order",
        "topic": "order",
        "title": "Як оформити замовлення",
        "tags": ["замовлення", "оформлення", "купити", "оплатити"],
        "body": (
            "Щоб оформити: обрати модель і розмір, які є в наявності; "
            "одним повідомленням зібрати ПІБ, телефон, місто і відділення або поштомат Нової пошти; "
            "коротко повторити замовлення і дочекатися підтвердження; "
            "після «Так» надіслати кнопку онлайн-оплати. "
            "Кілька розмірів або кілька товарів можна зібрати в одне замовлення, якщо кожна позиція є в наявності. "
            "ТТН створюється після відправки, не в момент оплати."
        ),
    },
    {
        "id": "photos",
        "topic": "photos",
        "title": "Фото і відео товару",
        "tags": ["фото", "відео", "знімок", "картинка"],
        "body": (
            "Фото товару надсилай файлом через send_product_photos, не посиланням. "
            "Кажи, що фото надіслано, лише якщо інструмент повернув ok. "
            "Відео обіцяй тільки якщо воно є в даних товару. Якщо фото немає — опиши модель текстом: ціна, тканина, розміри."
        ),
    },
]


def ensure() -> int:
    db.init_db()
    n = db.upsert_knowledge(_ARTICLES, origin="static")
    try:
        from . import size_charts
        n += size_charts.ensure_seed()
    except Exception:
        pass
    return n


def articles() -> list[dict]:
    ensure()
    return db.list_knowledge()


_UA_LAT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ye",
    "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "yi", "й": "i", "к": "k", "л": "l",
    "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ь": "",
    "ю": "yu", "я": "ya", "ы": "y", "э": "e", "ъ": "",
})


def slugify_id(text: str) -> str:
    raw = (text or "").strip().lower().translate(_UA_LAT)
    raw = re.sub(r"[^a-z0-9]+", "-", raw)
    raw = re.sub(r"-+", "-", raw).strip("-")
    return (raw or "article")[:64]


def save_article(payload: dict) -> dict:
    ensure()
    data = dict(payload or {})
    if not (data.get("id") or "").strip():
        data["id"] = slugify_id(data.get("title") or "article")
    return db.save_knowledge_article(data, origin="manual")


def delete_article(article_id: str) -> bool:
    ensure()
    return db.delete_knowledge(article_id)


def topics() -> list[str]:
    seen = []
    for a in articles():
        t = (a.get("topic") or "general").strip()
        if t and t not in seen:
            seen.append(t)
    for t in ("delivery", "payment", "returns", "sizing", "size_chart", "contacts", "about", "wholesale", "order", "discounts", "general"):
        if t not in seen:
            seen.append(t)
    return seen


def _forced_ids(text: str) -> list[str]:
    folded = (text or "").lower()
    found = []
    for keys, article_id in _ROUTES:
        if any(key in folded for key in keys) and article_id not in found:
            found.append(article_id)
    return found


_SIZE_CHART_ASK = re.compile(
    r"сітк|розмірн|напівобхват|обхват\s+груд|обхват\s+пояс|стегн|плеч|"
    r"довжина\s+рукава|довжина\s+кроку|в\s+см\b",
    re.I,
)


def search(query: str, limit: int = 3) -> list[dict]:
    """Повертає статті за змістом питання, найрелевантніші спочатку."""
    items = articles()
    by_id = {item["id"]: item for item in items}
    tokens = _tokens(query)
    scored: list[tuple[int, dict]] = []
    forced = set(_forced_ids(query))
    fts_hits = set(db.search_knowledge_ids(query, 12))
    wants_chart = bool(_SIZE_CHART_ASK.search(query or ""))
    for item in items:
        hay_title = (item.get("title") or "").lower()
        hay_tags = " ".join(item.get("tags") or []).lower()
        hay_body = (item.get("body") or "").lower()
        score = 12 if item["id"] in forced else 0
        if item["id"] in fts_hits:
            score += 5
        if wants_chart and (item.get("topic") or "") == "size_chart":
            score += 8
        for token in tokens:
            if token in hay_title or token in hay_tags:
                score += 4
            elif token in hay_body:
                score += 1
        if score >= 4 or item["id"] in forced:
            scored.append((score, item))
    # Якщо питають сітку по моделі — підмішати точний chart
    if wants_chart or any(t in (query or "").lower() for t in ("wolf", "zulu", "зулу", "charlie", "olive", "alpha")):
        try:
            from . import size_charts
            hit = size_charts.find_chart(query or "")
            if hit and hit.get("id") in by_id:
                scored.append((30, by_id[hit["id"]]))
        except Exception:
            pass
    scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    out = []
    seen = set()
    for _, item in scored:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        out.append(item)
        if len(out) >= limit:
            break
    for article_id in forced:
        if article_id in by_id and article_id not in seen and len(out) < limit:
            out.append(by_id[article_id])
    return out


def _wants_products(text: str) -> bool:
    folded = (text or "").lower()
    productish = any(hint in folded for hint in _PRODUCT_HINTS) or bool(
        re.search(r"\b(xs|s|m|l|xl|xxl|2xl|3xl)\b", folded)
    )
    if not productish:
        return False
    policy = any(key in folded for key in ("достав", "пошт", "поверн", "обмін", "графік", "опт", "гурт"))
    about_item = any(
        hint in folded
        for hint in (
            "штани", "штан", "курт", "худі", "поло", "кофт", "футбол", "жилет",
            "bravo", "браво", "alpha", "альфа", "delta", "дельта", "wolf", "ткан", "колір", "фото",
        )
    )
    if policy and not about_item:
        return False
    return True


def _product_line(product: dict) -> str:
    facts = product.get("facts") or {}
    sizes = []
    for size in product.get("sizes") or []:
        label = str(size.get("label") or "").strip()
        units = int(size.get("stock") or 0)
        if label and units > 0:
            sizes.append(f"{label} ({units})")
    bits = [
        f"{product.get('name')} (id {product.get('id')})",
        f"{product.get('price')} грн",
    ]
    old = product.get("old_price")
    if old and int(old) > int(product.get("price") or 0):
        bits.append(f"стара ціна {old} грн")
    if facts.get("discount_percentage"):
        bits.append(f"знижка {facts['discount_percentage']}%")
    if product.get("category"):
        bits.append(str(product["category"]))
    if facts.get("colors"):
        bits.append("кольори: " + ", ".join(facts["colors"]))
    if facts.get("fabric"):
        bits.append("тканина: " + str(facts["fabric"]))
    short = (facts.get("short") or "").strip()
    if short:
        bits.append(short[:180])
    bits.append("розміри в наявності: " + (", ".join(sizes) if sizes else "немає"))
    if facts.get("free_delivery"):
        bits.append("на картці є позначка безкоштовної доставки")
    return "; ".join(bits)


def context_for(text: str, product_limit: int = 4) -> str:
    """Короткий блок для моделі: довідка + релевантні товари."""
    found = search(text, 2)
    products = db.search_catalog_text(text, product_limit) if _wants_products(text) else []
    lines = [
        "Контекст бази знань 13pm. Відповідай звідси, українською, коротко («ваш/вам»), 1–3 реченнями.",
        "Не вигадуй ціну, наявність, комісію, строк чи знижку, якщо їх немає нижче.",
        "Якщо короткий запис і цитата зі сторінки розходяться — вір цитаті зі сторінки.",
    ]
    if found:
        for article in found:
            body = (article.get("body") or "").strip()
            if len(body) > 900:
                body = body[:900].rstrip() + "…"
            lines.append(f"[{article.get('title')}]\n{body}")
    elif not products:
        lines.append("За цим питанням у базі немає ні довідки, ні товару. Скажи про це прямо.")
    if products:
        lines.append(
            "Схожі товари з каталогу. Перед фразою «є в наявності» або замовленням виклич check_stock."
        )
        for product in products:
            lines.append("- " + _product_line(product))
    elif _wants_products(text):
        lines.append("У каталозі за цим формулюванням товарів не знайдено. Не вигадуй модель.")
    return "\n".join(lines)


def lookup(query: str) -> dict:
    found = search(query, 3)
    products = db.search_catalog_text(query, 6) if _wants_products(query) or not found else []
    return {
        "ok": bool(found or products),
        "articles": [
            {"id": item["id"], "title": item["title"], "topic": item["topic"], "body": item["body"]}
            for item in found
        ],
        "products": [
            {
                "product_id": product["id"],
                "name": product.get("name"),
                "price": product.get("price"),
                "old_price": product.get("old_price"),
                "category": product.get("category"),
                "facts": {
                    "fabric": (product.get("facts") or {}).get("fabric"),
                    "colors": (product.get("facts") or {}).get("colors"),
                    "short": ((product.get("facts") or {}).get("short") or "")[:240],
                },
                "sizes_in_stock": [
                    f"{size.get('label')} ({int(size.get('stock') or 0)})"
                    for size in (product.get("sizes") or [])
                    if size.get("label") and int(size.get("stock") or 0) > 0
                ],
            }
            for product in products
        ],
        "say": "Відповідай лише з articles і products. Якщо порожньо — скажи, що в базі цього немає.",
    }


def _clean_excerpt(text: str, limit: int = 1800) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text or "").strip()
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


async def refresh_from_site() -> dict:
    """Оновлює статті, які мають жити з сайту: контакти і тексти політик."""
    from . import shop

    ensure()
    updated = []
    try:
        store = await shop.fetch_store()
    except Exception as exc:
        return {"ok": False, "error": str(exc), "updated": updated}
    contact = store.get("contact") or {}
    phones = contact.get("phones") or []
    phone = ""
    if phones and isinstance(phones[0], dict):
        phone = phones[0].get("display") or phones[0].get("tel") or ""
    schedule = contact.get("schedule") or []
    schedule_text = "; ".join(str(item) for item in schedule) or "графік на сайті не вказано"
    socials = []
    for item in store.get("social") or []:
        if isinstance(item, dict) and item.get("label"):
            socials.append(f"{item['label']}: {item.get('handle') or item.get('href') or ''}".strip())
    db.upsert_knowledge([{
        "id": "contacts",
        "topic": "contacts",
        "title": "Контакти і графік",
        "tags": _ARTICLES[1]["tags"],
        "body": (
            f"Магазин {store.get('name') or '13pm tactic'}, сайт {store.get('url') or 'https://13pm.com.ua'}. "
            f"Телефон: {phone or '+380 63 944 20 61'}. "
            f"Графік: {schedule_text}. "
            f"Соцмережі: {'; '.join(socials) if socials else 'Instagram @13pm.tactic'}. "
            "Поза графіком консультант у директі все одно відповідає і приймає замовлення. "
            "Питання, яке має закрити менеджер, передай і скажи, що відповідь буде в робочий час. "
            "Не вигадуй інший номер чи адресу магазину."
        ),
    }], origin="site")
    updated.append("contacts")

    pages = (
        ("delivery", "/delivery-and-payment", "Доставка та оплата", "Доставка", ["доставка", "нова пошта", "оплата"]),
        ("payment", "/delivery-and-payment", "Оплата", "Оплата", ["оплата", "післяплата", "комісія"]),
        ("returns", "/returns-and-exchange", "Обмін та повернення", "Повернення і обмін", ["повернення", "обмін", "брак"]),
        ("wholesale", "/cooperation", "Оптова закупівля", "Опт і співпраця", ["опт", "співпраця", "пошиття"]),
    )
    # delivery and payment share a page; store the full page once and slice headings.
    page_cache: dict[str, str] = {}
    for article_id, path, start, title, tags in pages:
        if path not in page_cache:
            try:
                page_cache[path] = await shop.fetch_page_section(path, start if article_id != "payment" else "Доставка та оплата")
            except Exception:
                page_cache[path] = ""
        full = page_cache[path]
        excerpt = full
        if article_id == "payment" and "Оплата" in full:
            excerpt = full[full.find("Оплата"):]
            if "Доставка" in excerpt[20:]:
                excerpt = excerpt[: excerpt.find("Доставка", 20)]
        elif article_id == "delivery" and "Доставка" in full:
            # keep payment+delivery together on the delivery article; payment article is the slice
            excerpt = full
        if not excerpt.strip():
            continue
        base = next((item for item in _ARTICLES if item["id"] == article_id), None)
        lead = (base["body"] + "\n\nЦитата зі сторінки сайту:\n") if base else "Цитата зі сторінки сайту:\n"
        # For delivery, the curated lead already has the numbers; site quote confirms them.
        if article_id == "delivery":
            body = lead + _clean_excerpt(excerpt, 1400)
        elif article_id == "payment":
            body = lead + _clean_excerpt(excerpt, 900)
        else:
            body = lead + _clean_excerpt(excerpt, 1400)
        db.upsert_knowledge([{
            "id": article_id,
            "topic": article_id,
            "title": title,
            "tags": (base["tags"] if base else tags),
            "body": body.strip(),
        }], origin="site")
        updated.append(article_id)
    return {"ok": True, "updated": updated}
