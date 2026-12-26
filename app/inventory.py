"""Наявність товарів: розміри, пошук, узгоджена відповідь для агента."""
from __future__ import annotations

import re
from typing import Any

from . import db, shop

# Широкий пошук «схоже на розмір» у тексті; сенс — у normalize_size (описки теж).
_SIZE_TOKEN_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яІіЇїЄєҐґ0-9])"
    r"(?:"
    r"(?P<a>\d{1,2})\s*[.\-–]?\s*[xхXХ]{1,5}\s*[lлLЛіІиИ]?"  # 2xl, 2xxl, 2 хл, 4.5.хл, 2x
    r"|(?P<b>[xхXХ]{1,5}\s*[lлLЛ])"  # xxl, ххл, xxxl
    r"|(?P<c>xs|хс)"
    r"|(?P<d>[sSсСmMмМlLлЛ])"  # s/m/l + кирилиця
    r")"
    r"(?![A-Za-zА-Яа-яІіЇїЄєҐґ0-9])",
    re.I,
)
_CYR_TO_LAT = {
    "Х": "X", "х": "x", "Л": "L", "л": "l",
    "С": "S", "с": "s", "М": "M", "м": "m",
    "І": "I", "і": "i", "И": "I", "и": "i",
}
_CANON_SIZES = ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL", "5XL", "6XL", "7XL")
_ALIAS = (
    (r"bravo|браво", "bravo"),
    (r"delta|дельта", "delta"),
    (r"alpha|альфа|альфа", "alpha"),
    (r"штан", "штан"),
    (r"курт", "курт"),
)


def normalize_size(size: str | None) -> str | None:
    """Єдиний мозок розміру: 2xxl / 2ххл / ХХЛ / 2 х л → 2XL тощо.

    Правила:
    - зайві X при цифрі — описка («2XXL» = 2XL, не 3XL);
    - без цифри X-и рахуємо: XL, XXL→2XL, XXXL→3XL…;
    - кирилиця Х/Л/С/М і пробіли/крапки ігноруються.
    """
    if not size:
        return None
    s = (size or "").strip()
    for a, b in _CYR_TO_LAT.items():
        s = s.replace(a, b)
    s = s.upper()
    s = re.sub(r"[\s.\-_–]+", "", s)
    # «7хі» / «7хи» / «XI» — опечатка замість XL
    s = re.sub(r"(\d)?X[IH]$", lambda m: f"{m.group(1) or ''}XL", s)
    s = s.replace("ХІ", "XL").replace("XІ", "XL")

    if s in ("XS", "S", "M", "L"):
        return s

    # N + X{k} + optional L  →  N XL  (2XXL, 2X, 3XXXL…)
    m = re.fullmatch(r"([1-9]\d?)X{1,6}L?", s)
    if m:
        n = int(m.group(1))
        if 2 <= n <= 9:
            return f"{n}XL"
        if n == 1:
            return "XL"

    # X{k}L без цифри: XL / XXL→2XL / XXXL→3XL…
    m = re.fullmatch(r"X{1,6}L", s)
    if m:
        k = len(m.group(0)) - 1  # кількість X
        if k == 1:
            return "XL"
        if 2 <= k <= 9:
            return f"{k}XL"

    # уже канонічне
    if s in _CANON_SIZES:
        return s
    return s if s else None


def extract_size(text: str) -> str | None:
    """Знайти розмір у фразі клієнта, включно з описами."""
    t = text or ""
    if not t.strip():
        return None
    best: str | None = None
    best_rank = -1
    rank = {s: i for i, s in enumerate(_CANON_SIZES)}
    for m in _SIZE_TOKEN_RE.finditer(t):
        raw = m.group(0)
        # «с» / «м» у середині слова вже відсічені lookaround;
        # одиночна «с»/«м» у довгій фразі без маркера розміру — слабкий сигнал
        ns = normalize_size(raw)
        if not ns or ns not in rank:
            # 5XL+ теж валідний токен (OOR далі)
            if ns and re.fullmatch(r"[5-9]XL", ns or ""):
                return ns
            continue
        # не брати голу «S/M/L» з довгого речення без «розмір/беру/…»
        if ns in ("S", "M", "L", "XS") and len(t) > 12:
            if not re.search(
                r"розмір|размер|бер[уемо]|потріб|нужн|хочу|давайте|оформ|відправ|"
                r"є\s*\?|наявн|liter|літер",
                t,
                re.I,
            ):
                continue
        r = rank[ns]
        if r > best_rank:
            best_rank = r
            best = ns
    return best


# Явний вибір літери («Я думаю L», «Можливо L», «розмір L відправимо»).
# Не плутати з «чи є розмір L?» — це stock_ask.
_SIZE_PREF_HINT = re.compile(
    r"(?:думаю|можливо|краще|беру|хочу|давайте|зроб(?:и|іть)|"
    r"відправ\w*|оформ\w*|залиша\w*|лиш\w*|потріб\w*|нужн\w*|надо|нада|"
    r"розмір|размер|тоді|ок|беремо|давай)",
    re.I,
)
_SIZE_QUESTION = re.compile(
    r"чи\s+є|є\s+в\s+наявн|наявн|які\s+розмір|підкаж\w*.{0,12}розмір",
    re.I,
)


def extract_size_preference(text: str) -> str | None:
    """Літера, яку клієнт свідомо обирає (не реклама і не «чи є L?»)."""
    t = (text or "").strip()
    if not t or len(t) > 160:
        return None
    if re.search(r"трафик|трафік|копия|копія|fb\b|instagram", t, re.I):
        return None
    # «XL думаю будет большая» — відгук про посадку, не підтвердження XL
    from . import retail as _retail_fit

    if _retail_fit.exchange_size_direction(t):
        return None
    if _SIZE_QUESTION.search(t) and not re.search(
        r"думаю|можливо|краще|беру|відправ|оформ|залиша", t, re.I
    ):
        return None
    letter = extract_size(t)
    if not letter:
        return None
    # Коротке «2xl» / «2xxl» / «XXL» — завжди вибір
    if len(t) <= 24 or re.fullmatch(r"[\s!?.]*[\wхХxXлЛ\d.\-–]+[\s!?.]*", t):
        return letter
    # У довшому тексті — якщо є натяк на вибір або літера XL-ряду
    if letter in ("XL", "2XL", "3XL", "4XL", "5XL", "6XL", "7XL") or _SIZE_PREF_HINT.search(t):
        return letter
    # «56 (xxl)» / дужки
    if re.search(r"[(\[].{0,6}" + re.escape(letter) + r".{0,6}[)\]]", t, re.I):
        return letter
    if re.search(r"[(\[]\s*[xх]{1,4}\s*[lл]", t, re.I):
        return letter
    return None


def _sizes_in_stock(product: dict) -> list[dict]:
    out = []
    for s in product.get("sizes") or []:
        label = normalize_size(str(s.get("label") or ""))
        units = int(s.get("stock") or 0)
        if label and units > 0:
            out.append({"size": label, "units": units})
    return out


def _local_size_stock(product_id: int, size: str | None, quantity: int = 1) -> dict | None:
    product = db.get_catalog_product(product_id)
    if not product:
        return None
    ns = normalize_size(size) if size else None
    if not ns:
        total = int(product.get("stock") or 0)
        return {
            "ok": True,
            "product_id": product_id,
            "name": product.get("name"),
            "size": None,
            "available_units": total,
            "can_order": total >= quantity and bool(product.get("in_stock")),
            "source": "catalog_feed",
        }
    for s in product.get("sizes") or []:
        if normalize_size(str(s.get("label") or "")) == ns:
            avail = int(s.get("stock") or 0)
            return {
                "ok": True,
                "product_id": product_id,
                "name": product.get("name"),
                "size": ns,
                "available_units": avail,
                "can_order": avail >= quantity,
                "source": "catalog_feed",
            }
    return {
        "ok": True,
        "product_id": product_id,
        "name": product.get("name"),
        "size": ns,
        "available_units": 0,
        "can_order": False,
        "source": "catalog_feed",
        "note": "Такого розміру немає в сітці цього товару",
    }


def _format_api_stock(product_id: int, size: str | None, quantity: int, payload: dict) -> dict | None:
    product = db.get_catalog_product(product_id) or {}
    name = product.get("name") or f"Товар {product_id}"
    checks = payload.get("stockChecks") if isinstance(payload, dict) else None
    if not isinstance(checks, list) or not checks:
        return None
    row = checks[0]
    avail = int(row.get("available") or 0)
    ns = normalize_size(row.get("size") or size)
    sufficient = bool(row.get("sufficient"))
    return {
        "ok": True,
        "product_id": product_id,
        "name": name,
        "size": ns,
        "available_units": avail,
        "can_order": sufficient and avail >= quantity,
        "source": "site_api",
    }


async def check_stock(product_id: int, size: str | None = None, quantity: int = 1) -> dict:
    """Єдиний формат наявності: спочатку LP-CRM, далі сайт, далі кеш каталогу."""
    from .config import cfg

    quantity = max(1, int(quantity or 1))
    ns = normalize_size(size) if size else None
    source = (cfg.catalog_source or "crm").lower()

    if source in ("crm", "lp_crm", "lp-crm", "auto"):
        try:
            from . import crm
            crm_stock = await crm.check_stock(int(product_id), ns, quantity)
            parsed = crm_stock.get("parsed") if isinstance(crm_stock, dict) else None
            if parsed and parsed.get("ok"):
                live_sizes = parsed.get("sizes_in_stock")
                if not live_sizes:
                    live_sizes = _sizes_in_stock(db.get_catalog_product(product_id) or {})
                parsed["sizes_in_stock"] = live_sizes
                return parsed
            # товар реально відсутній у CRM — не маскуємо фейковим site ok
            if isinstance(crm_stock, dict) and crm_stock.get("error") and "не знайдено" in str(crm_stock.get("error") or "").lower():
                local = _local_size_stock(product_id, ns, quantity)
                if local:
                    local["sizes_in_stock"] = _sizes_in_stock(db.get_catalog_product(product_id) or {})
                    local["api_error"] = crm_stock.get("error")
                    local["verified"] = False
                    local["say"] = "CRM не знайшла товар. Не гарантуй наявність."
                    return local
                return {"ok": False, "error": crm_stock.get("error"), "product_id": product_id}
        except Exception:
            import logging
            logging.getLogger("inventory").exception("crm check_stock")

    api = await shop.check_stock(product_id, ns, quantity)
    if api.get("ok"):
        parsed = _format_api_stock(product_id, ns, quantity, api.get("stock") or {})
        if parsed:
            parsed["sizes_in_stock"] = _sizes_in_stock(db.get_catalog_product(product_id) or {})
            parsed["verified"] = True
            if parsed["can_order"]:
                parsed["say"] = "Сайт підтвердив залишок. Можна казати, що розмір є, і після згоди клієнта save_draft."
            else:
                parsed["say"] = "Сайт підтвердив: цього розміру немає в потрібній кількості. Не обіцяй наявність."
            return parsed
    local = _local_size_stock(product_id, ns, quantity)
    if local:
        local["sizes_in_stock"] = _sizes_in_stock(db.get_catalog_product(product_id) or {})
        local["api_error"] = api.get("error")
        # після CRM-sync кеш вважаємо перевіреним джерелом залишків
        local["verified"] = bool((db.get_catalog_product(product_id) or {}).get("facts", {}).get("source") == "lp_crm")
        if local["verified"]:
            local["source"] = "lp_crm_cache"
            local["say"] = (
                "Каталог CRM: розмір є." if local.get("can_order")
                else "Каталог CRM: цього розміру немає."
            )
        else:
            local["say"] = "Сайт не відповів, це лише кеш каталогу. Не гарантуй наявність — скажи, що залишок зараз не підтверджено."
        return local
    return {"ok": False, "error": api.get("error") or "Товар не знайдено", "product_id": product_id}


def _query_pool(query: str | None) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return [p for p in db.list_catalog() if p.get("in_stock")]
    pool = db.search_catalog_text(q, 40)
    if re.search(r"штан", q, re.I):
        pants = [
            p for p in pool
            if re.search(r"штан", p.get("name") or "", re.I)
            and "комплект" not in (p.get("name") or "").lower()
        ]
        if pants:
            return pants
    return pool


def find_products_by_size(size: str, query: str | None = None, limit: int = 12) -> dict:
    ns = normalize_size(size)
    if not ns:
        return {"ok": False, "error": "Не зрозумів розмір"}
    q = (query or "").strip()
    pool = _query_pool(q)
    matches: list[dict] = []
    for p in pool:
        for s in p.get("sizes") or []:
            if normalize_size(str(s.get("label") or "")) != ns:
                continue
            avail = int(s.get("stock") or 0)
            if avail <= 0:
                break
            matches.append({
                "product_id": p["id"],
                "name": p.get("name"),
                "price": p.get("price"),
                "size": ns,
                "available_units": avail,
                "verified": False,
            })
            break
    matches.sort(key=lambda x: (-x["available_units"], x.get("name") or ""))
    return {
        "ok": True,
        "size": ns,
        "query": q or None,
        "count": len(matches),
        "products": matches[:limit],
        "say": (
            "Це кеш каталогу (verified=false). Перед фразою «є в наявності» виклич check_stock "
            "по кожній моделі, яку обіцяєш. Переліч клієнту тільки ці товари."
        ),
    }


async def verify_products_in_size(rows: list[dict], size: str, limit: int = 3) -> list[dict]:
    """Жива перевірка наявності для списку з find_products_by_size."""
    ns = normalize_size(size)
    out: list[dict] = []
    for row in rows or []:
        if len(out) >= limit:
            break
        pid = row.get("product_id")
        if not pid or not ns:
            continue
        try:
            stock = await check_stock(int(pid), ns, 1)
        except Exception:
            stock = {}
        if not stock.get("can_order"):
            continue
        item = dict(row)
        item["available_units"] = stock.get("available_units", row.get("available_units"))
        item["verified"] = bool(stock.get("verified"))
        item["price"] = row.get("price") or stock.get("price")
        out.append(item)
    return out


def complementary_products(product_name: str, size: str | None = None, limit: int = 2) -> list[dict]:
    """Крос-селл: штани↔куртка під розмір клієнта (кеш каталогу)."""
    from . import retail

    q = retail.complementary_query(product_name or "")
    if not q:
        return []
    if size:
        found = find_products_by_size(size, q, limit=limit)
        return found.get("products") or []
    return (resolve_products(q, limit=limit).get("products") or [])[:limit]


# Довші / точніші ключі першими — щоб «alpha softshell» не зводилось лише до softshell.
_MODEL_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("alpha softshell", ("alpha softshell", "альфа softshell", "alpha soft", "альфа soft")),
    ("bravo softshell", ("bravo softshell", "браво softshell", "bravo soft", "браво soft")),
    ("wolfhart", ("wolfhart", "вольфхарт", "wolf", "вольф")),
    ("softshell", ("softshell", "софтшел")),
    ("bravo", ("bravo", "браво")),
    ("alpha", ("alpha", "альфа")),
    ("delta", ("delta", "дельта")),
    ("zulu", ("zulu", "зулу")),
    ("charlie", ("charlie", "чарлі")),
)


def _fold_model_text(text: str) -> str:
    t = (text or "").lower().replace("ё", "е")
    for src, dst in (
        ("вольфхарт", "wolfhart"),
        ("альфою", "alpha"),
        ("альфой", "alpha"),
        ("альфу", "alpha"),
        ("альфи", "alpha"),
        ("альфа", "alpha"),
        ("браво", "bravo"),
        ("дельтою", "delta"),
        ("дельтой", "delta"),
        ("дельту", "delta"),
        ("дельти", "delta"),
        ("дельта", "delta"),
        ("зулу", "zulu"),
        ("чарлі", "charlie"),
        ("софтшелл", "softshell"),
        ("софтшел", "softshell"),
        ("вольфа", "wolf"),
        ("вольфу", "wolf"),
        ("вольф", "wolf"),
    ):
        t = t.replace(src, dst)
    # залишок стемів після відмін (« альф », « дельт »)
    t = re.sub(r"\bальф\b", "alpha", t)
    t = re.sub(r"\bдельт\b", "delta", t)
    return t


def detected_model_keys(text: str) -> list[str]:
    """Які моделі згадані в запиті клієнта (у порядку специфічності)."""
    low = _fold_model_text(text)
    found: list[str] = []
    for key, aliases in _MODEL_HINTS:
        if any(a in low for a in aliases):
            # softshell окремо не додаємо, якщо вже є alpha/bravo softshell
            if key == "softshell" and any(x.endswith("softshell") and x != "softshell" for x in found):
                continue
            if key == "alpha" and "alpha softshell" in found:
                continue
            if key == "bravo" and "bravo softshell" in found:
                continue
            if key not in found:
                found.append(key)
    # Рекламний ярлик «Зимова куртка» у цього магазину = WOLFHART, не куртка Softshell.
    # Явний Softshell у тексті лишає jacket Softshell.
    if (
        re.search(r"зимов\w*\s+куртк", low)
        and "softshell" not in found
        and "wolfhart" not in found
        and "alpha softshell" not in found
    ):
        found.insert(0, "wolfhart")
    return found


def sku_line(text: str | None) -> str | None:
    """Лінійка SKU: alpha_softshell ≠ alpha; wolfhart ≠ jacket_softshell."""
    keys = detected_model_keys(text or "")
    if not keys:
        low = _fold_model_text(text or "")
        if "softshell" in low and "курт" in low:
            return "jacket_softshell"
        return None
    key = keys[0]
    if key == "softshell":
        return "jacket_softshell"
    return key.replace(" ", "_")


def same_sku_line(a: str | None, b: str | None) -> bool:
    la, lb = sku_line(a), sku_line(b)
    return bool(la and lb and la == lb)


def _color_tokens(query: str) -> set[str]:
    q = _fold_model_text(query or "")
    found: set[str] = set()
    # Word-ish: не ловити «сер» у «середні», «син» у випадкових стемах без кольору
    patterns = (
        (r"oliv|олив|olive", "olive"),
        (r"чорн|black|блэк", "black"),
        (r"темно[\s\-]?син|тёмн\w*\s*син|\bblue\b|(?<![а-яіїєґa-z])син(?:ій|і|я|є|ього|ому)?(?![а-яіїєґa-z])", "blue"),
        (r"\bсір(?:ий|а|е|і)?\b|\bсер(?:ий|а|е|і)?\b|\bgray\b|\bgrey\b", "grey"),
    )
    for pat, token in patterns:
        if re.search(pat, q, re.I):
            found.add(token)
    return found


def _row_color_tokens(row: dict) -> set[str]:
    blob = " ".join(
        [
            str(row.get("name") or ""),
            " ".join(str(c) for c in (row.get("colors") or []) if c),
        ]
    )
    return _color_tokens(blob)


def pick_best_product(query: str, rows: list[dict] | None) -> dict | None:
    """Обрати товар під конкретну модель з запиту (Alpha ≠ Softshell-куртка / Alpha Softshell)."""
    if not rows:
        return None
    models = detected_model_keys(query)
    want_colors = _color_tokens(query)
    q_soft = "softshell" in models or "alpha softshell" in models or "bravo softshell" in models
    q_no_hood = bool(re.search(r"без\s+капюш", query or "", re.I))

    def _name(row: dict) -> str:
        return _fold_model_text(row.get("name") or "")

    def _color_score(row: dict) -> int:
        if not want_colors:
            return 0
        have = _row_color_tokens(row)
        return 10 if want_colors & have else -5

    def _hood_score(row: dict) -> int:
        nm = row.get("name") or ""
        no_hood = bool(re.search(r"без\s+капюш", nm, re.I))
        if q_no_hood:
            return 5 if no_hood else -3
        # За замовчуванням — звичайна кофта з капюшоном, не «без капюшону»
        return -8 if no_hood else 0

    candidates: list[tuple[int, dict]] = []
    if models:
        for model in models:
            for row in rows:
                nm = _name(row)
                hit = False
                if model == "alpha":
                    if "alpha" in nm and not ("softshell" in nm and not q_soft):
                        hit = True
                elif model == "alpha softshell":
                    hit = "alpha" in nm and "softshell" in nm
                elif model == "softshell":
                    hit = "softshell" in nm and "курт" in nm
                    if not hit:
                        hit = "softshell" in nm and "alpha" not in nm
                elif model == "bravo":
                    hit = "bravo" in nm and "softshell" not in nm
                elif model == "bravo softshell":
                    hit = ("bravo" in nm and "softshell" in nm) or ("softshell" in nm and "курт" in nm)
                elif model in ("wolfhart", "delta", "zulu", "charlie"):
                    token = "wolf" if model == "wolfhart" else model
                    hit = token in nm
                if hit:
                    candidates.append((20 + _color_score(row) + _hood_score(row), row))
        if not candidates:
            for model in models:
                token = "wolf" if model == "wolfhart" else model.split()[0]
                for row in rows:
                    if token in _name(row):
                        # не тягнути softshell-штани, якщо клієнт не просив softshell
                        if "softshell" in _name(row) and not q_soft and token in ("alpha", "bravo"):
                            continue
                        candidates.append((10 + _color_score(row) + _hood_score(row), row))
    else:
        for row in rows:
            candidates.append((_color_score(row) + _hood_score(row), row))

    if not candidates:
        return rows[0]
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def resolve_products(query: str, limit: int = 6) -> dict:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Порожній запит"}
    # «1599, зараз діють знижки» без моделі інакше тягне CHARLIE з тією ж ціною
    if not detected_model_keys(q) and not re.search(
        r"штани|штан|куртк|кофт|худі|hoodie|softshell|софтшел|"
        r"ремін|поло|кепк|панам|сороч|футбол|комплект|фліс|"
        r"olive|олива|чорн|син",
        q,
        re.I,
    ):
        return {"ok": False, "error": "Немає назви моделі", "products": [], "say": ""}
    products = db.search_catalog_text(q, limit * 2)
    # Ярлик на кшталт «Зимова куртка» / «Альфа софтшел» шукаємо ще й за канонічною моделлю
    models = detected_model_keys(q)
    if models:
        extra = db.search_catalog_text(models[0].replace("_", " "), limit * 2)
        seen = {p.get("id") for p in products}
        for row in extra:
            if row.get("id") not in seen:
                products.append(row)
                seen.add(row.get("id"))
    # Пошук уже відсортований. Додатковий rank за довжиною назви піднімав не той товар.
    ordered = []
    for index, product in enumerate(products):
        name = (product.get("name") or "").lower()
        kit = "комплект" in name and "комплект" not in q.lower()
        ordered.append((1 if kit else 0, index, product))
    ordered.sort()
    cards = [enrich_product_card(product) for _, _, product in ordered[: max(limit, 8)]]
    # Точна модель з запиту — першою (Alpha / Softshell / WOLFHART…)
    best = pick_best_product(q, cards)
    if best and cards and best is not cards[0]:
        cards = [best] + [c for c in cards if c.get("product_id") != best.get("product_id")]
    cards = cards[:limit]
    return {
        "ok": bool(cards),
        "products": cards,
        "say": "Бери product_id і price тільки звідси. Не змішуй ціну сусідньої моделі.",
    }


def enrich_product_card(product: dict) -> dict:
    facts = product.get("facts") or {}
    return {
        "product_id": product["id"],
        "name": product.get("name"),
        "price": product.get("price"),
        "old_price": product.get("old_price"),
        "category": product.get("category"),
        "in_stock": bool(product.get("in_stock")),
        "photos": len(product.get("images") or []),
        "fabric": facts.get("fabric") or None,
        "colors": facts.get("colors") or [],
        "short": (facts.get("short") or "")[:180],
        "sizes_in_stock": _sizes_in_stock(product),
    }


def message_hints(text: str, draft: dict | None = None) -> str | None:
    """Коротка підказка моделі під конкретне повідомлення."""
    from . import sizing

    t = (text or "").lower()
    hints: list[str] = []
    draft = draft or {}
    parsed = sizing.parse_measurements(text)
    letter_now = extract_size_preference(text) or extract_size(text)
    # Спочатку заміри — навіть якщо в історії є SIZE_HELP.
    # Але явна літера («56 (xxl)», «2xxl») важливіша за голий UA.
    if parsed.get("complete") and not (
        letter_now and (parsed.get("ua_size") or not (parsed.get("height_cm") and parsed.get("weight_kg")))
    ):
        return (
            "У повідомленні є зріст/вага або UA-розмір. Обов’язково виклич suggest_size "
            "і відповідай майже дослівно полем say. Не проси зріст/вагу знову."
        )
    if letter_now and parsed.get("ua_size") and not (parsed.get("height_cm") and parsed.get("weight_kg")):
        hints.append(
            f"Клієнт дав UA {parsed['ua_size']} і літеру {letter_now} — бери {letter_now} "
            "(suggest_size з text=повідомлення). Не підміняй таблицею UA."
        )
    has_items = bool(draft.get("items"))
    interest = (draft.get("interest_product_name") or "")
    color_toks = _color_tokens(text)
    # Очікування — до lock на оформлення
    if re.search(
        r"очіку\w+|чекатиму|буду\s+чекат|напиш\w+\s+коли|як\s+з.?явит|повідомт\w+",
        t,
        re.I,
    ):
        return (
            "Клієнт чекає (колір/розмір) — підтверди очікування, pause: не оформлюй інший колір "
            "і не проси ПІБ зараз."
        )
    # Уже є конкретна модель (WOLFHART тощо) — не пропонуй знову Softshell / CAT_*
    if draft.get("interest_product_id") and re.search(
        r"wolf|bravo|delta|zulu|charlie|alpha", interest, re.I
    ):
        sz = letter_now or draft.get("fit_size") or ""
        # Колір змінився — не lock на старий SKU (олива vs чорна)
        if color_toks and not (color_toks & _row_color_tokens({"name": interest})):
            color_ua = {"black": "чорний", "olive": "олива", "blue": "синій", "grey": "сірий"}
            want = ", ".join(color_ua.get(c, c) for c in sorted(color_toks))
            return (
                f"У чернетці була {interest}, але клієнт зараз просить колір {want}"
                + (f", розмір {sz}" if sz else "")
                + ". resolve_products під цей колір тієї ж моделі + check_stock. "
                "Не оформлюй старий колір і не кажи «немає в базі» без перевірки."
            )
        if letter_now and letter_now != draft.get("fit_size"):
            return (
                f"У чернетці {interest}, клієнт щойно обрав розмір {letter_now}. "
                "fit_size=цей розмір, check_stock, далі оформлення. Не питай зріст знову."
            )
        return (
            f"У чернетці вже модель {interest}"
            + (f", розмір {sz}" if sz else "")
            + ". НЕ змінюй на Softshell і не питай категорію знову. "
            "check_stock на цю модель, далі оформлення (ПІБ/тел/НП) або підтвердження."
        )
    if re.search(r"\bcat_pants\b|штани", t) and not re.search(r"браво|alpha|альфа|delta|дельта", t):
        return (
            "Клієнт обрав категорію штани. Виклич find_products_by_size(size=fit_size або з чернетки, query='штани') "
            "або resolve_products('штани'). Коротко порівняй 2–3 моделі + ціни + наявність розміру. Запитай яку беремо."
        )
    if re.search(r"\bcat_jacket\b|куртк", t) and not re.search(r"wolf|softshell|софтшел", t):
        if draft.get("interest_product_id"):
            return (
                f"Клієнт підтвердив куртку; у чернетці вже {interest or 'модель'}. "
                "Не резолви Softshell замість неї. check_stock / оформлення."
            )
        return (
            "Клієнт обрав категорію куртки. Виклич find_products_by_size(..., query='куртка') або resolve_products('куртка'). "
            "Порівняй Softshell / Wolfhart коротко, запропонуй фото і вибір."
        )
    if re.search(r"\bcat_hoodie\b|худі|кофт", t):
        return (
            "Клієнт обрав худі/кофту. resolve_products або find_products_by_size з query='худі'. "
            "Покажи 2–3 варіанти з цінами."
        )
    if re.search(r"\bcat_other\b", t):
        return (
            "Клієнт натиснув «Інше». Запитай одним реченням, що шукає (жива назва моделі), без списку всього каталогу."
        )
    if draft.get("fit_size") and re.search(r"замов|оформ|бер(у|емо)|куплю|хочу", t):
        if not has_items:
            return (
                f"Розмір уже підібраний: {draft['fit_size']}, але модель не обрана. "
                "НЕ проси зріст і вагу. Уточни товар кнопками Штани/Куртка/Худі (CAT_*), потім покажи варіанти. "
                "Не save_draft і не проси ПІБ, поки немає конкретної моделі."
            )
        return (
            f"Розмір уже підібраний: {draft['fit_size']}. НЕ проси зріст і вагу. "
            "Підтверди товар, save_draft з цим розміром, далі ПІБ + телефон + місто + відділення НП."
        )
    if not has_items and re.search(
        r"хочу\s+замовити|замовити\s+зі\s+знижк|цікавить|що\s+порекоменд|які\s+є\s*\?|"
        r"що\s+є\s+в\s+наявност|оформити\s+замов|^замовити$",
        t,
    ) and not any(re.search(p, t) for p, _ in _ALIAS):
        return (
            "Неясно, який одяг потрібен. Уточни категорію: Штани / Куртка / Худі (кнопки CAT_PANTS, CAT_JACKET, CAT_HOODIE). "
            "Не вигадуй модель і не оформлюй замовлення."
        )
    if "size_help" in t or "підібрати мій розмір" in t or "допоможіть підібрати" in t or re.search(
        r"як підібрати розмір|підкаж(іть|и).{0,20}розмір|який розмір|допомо(жи|жіть).{0,20}розмір", t
    ):
        if draft.get("fit_size"):
            return (
                f"Розмір уже є в чернетці: {draft['fit_size']}. Не питай заміри знову — "
                "якщо моделі немає, уточни штани/куртку/худі кнопками."
            )
        return (
            "Клієнт просить підібрати розмір, але замірів ще немає. Відповідь майже дослівно: "
            "«Напишіть, будь ласка, зріст і вагу — підберу розмір 👌» "
            "або «Так, підкажу 👌 Напишіть зріст і вагу — перевірю розмір і наявність. Відповім одразу ⚡». "
            "Не став розмір і не шли список літер, поки немає замірів."
        )
    size = extract_size_preference(text) or (
        extract_size(text) if not re.search(r"трафик|трафік|копия|fb\b", text or "", re.I) else None
    )
    if size:
        hints.append(
            f"У повідомленні згадано розмір {size} (описки вже зведені до канону): "
            f"збережи fit_size={size!r} — явний вибір важливіший за UA/зріст-вагу; check_stock."
        )
    # Колір — щоб LLM не оформлював стару оливу замість чорної
    if color_toks:
        color_ua = {"black": "чорний", "olive": "олива", "blue": "синій", "grey": "сірий"}
        want = ", ".join(color_ua.get(c, c) for c in sorted(color_toks))
        cur = (draft.get("interest_product_name") or "")
        hints.append(
            f"Клієнт про колір: {want}. resolve_products саме під цей колір тієї ж моделі "
            f"(зараз у чернетці: {cur or '—'}). Не кажи «немає», поки check_stock/каталог не перевірив."
        )
    if re.search(r"pay_full|pay_cod|післяплат|накладен|при отриманн|онлайн оплат", t):
        return (
            "Клієнт обрав спосіб оплати. Виклич create_payment(confirm=true) один раз. "
            "Не пиши суму і не шли кнопку окремо — інструмент надішле одне повідомлення."
        )
    if re.search(r"(беру|замов|оформ|куплю|давай|order_confirm_yes|так\s*✅|^так$)", t):
        hints.append(
            "Замовлення підтверджене, спосіб оплати ще не обраний. Не викликай create_payment. "
            "Одним повідомленням запитай: кнопки «Онлайн оплата» PAY_FULL і «Післяплата» PAY_COD."
        )
    if re.search(r"(наявн|в наявності|які)", t) and size:
        hints.append("Питання про наявність: відповідай лише з find_products_by_size або check_stock.")
    for pattern, _ in _ALIAS:
        if re.search(pattern, t):
            hints.append(
                "Згадано модель — resolve_products за назвою, потім product_details/check_stock. "
                "Не пиши «немає інформації», якщо resolve_products щось знайшов."
            )
            break
    if re.search(r"сітк|розмірн|напівобхват|обхват\s+груд|обхват\s+пояс|стегн|довжина\s+рукава|довжина\s+кроку", t):
        hints.append(
            "Клієнт просить розмірну сітку/обхвати в см. Виклич lookup_size_chart(query=модель). "
            "Не вигадуй сантиметри. Якщо моделі немає в базі — скажи прямо."
        )
    if re.search(r"різниц|чим\s+відріз|порівня|що\s+краще|wolf.*bravo|bravo.*wolf", t):
        hints.append(
            "Порівняння моделей: resolve_products по кожній назві, 1–2 відмінності, ціни, "
            "check_stock на fit_size якщо є, одне питання яку беремо. Без портянки."
        )
    if draft.get("items") and not draft.get("cross_sell_offered") and re.search(
        r"беру|оформ|замов|так\b|ок\b", t
    ):
        hints.append(
            "Після підтвердження основного товару можна одним реченням запропонувати комплект "
            "(штани↔куртка), без тиску. Познач у відповіді мʼяко."
        )
    if not hints:
        return None
    hints.append("Не супереч попередній відповіді в чаті без свіжого check_stock.")
    hints.append("Умови доставки, оплати, повернення і графік бери з контексту бази знань, не змінюй цифри.")
    return " ".join(hints)


def product_id_from_chunk_ref(ref: str) -> int | None:
    try:
        return int(str(ref).split(":", 1)[0])
    except (ValueError, IndexError):
        return None