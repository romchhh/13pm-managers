"""Відновлення чернетки замовлення з контексту діалогу (interest / історія).

Єдине джерело правди — reconcile_draft(): товар, розмір, контакти.
Викликати перед save / recap / оплатою / LLM-контекстом.
"""
from __future__ import annotations

import re
from typing import Any

from . import db, inventory

_PRODUCT_OUT = re.compile(
    r"(?:бачу|беремо|перевірили|оформлюємо|перевіримо)[^.!\n]{0,40}?"
    r"(штани|куртк\w*|худі|кофт\w*|wolfhart|bravo|alpha|delta|zulu|зулу|charlie|softshell)"
    r"[^.!\n]{0,60}",
    re.I,
)

# Іменована модель важливіша за «просто куртка Softshell»
_MODEL_SCORE = (
    (re.compile(r"wolfhart|вольфхарт|\bwolf\b", re.I), 100),
    (re.compile(r"bravo|браво", re.I), 90),
    (re.compile(r"delta|дельта", re.I), 90),
    (re.compile(r"zulu|зулу", re.I), 90),
    (re.compile(r"charlie", re.I), 90),
    (re.compile(r"alpha\s*softshell|альф\w*\s*soft|альф\w*\s*софт", re.I), 80),
    (re.compile(r"\balpha\b|альф\w*", re.I), 70),
    (re.compile(r"флісов\w*\s+кофт|кофта\s+(?:blue|дснс)|дснс", re.I), 60),
    (re.compile(r"худі|hoodie|\bnorth\b", re.I), 55),
    (re.compile(r"softshell|софтшел|13pm\s*soft", re.I), 35),
    # Аксесуари — свідомо слабкі, щоб не перебивати куртку/кофту з реклами
    (re.compile(r"кепк|шапк|панам|рукавиц|\bбаф\b|ремін|окуляр", re.I), 5),
)
_SPECIFIC_MODEL = re.compile(
    r"wolfhart|вольфхарт|\bwolf\b|bravo|браво|delta|дельта|"
    r"zulu|зулу|charlie|alpha|альф\w*|зимов\w*\s+куртк",
    re.I,
)
_GENERIC_SOFTSHELL = re.compile(r"softshell|софтшел|13pm\s*soft", re.I)
_CATEGORY_ONLY = re.compile(
    r"^(?:так[,.]?\s*)?(?:беру\s+|замовляю\s+|хочу\s+)?"
    r"(?:штани|куртк\w*|худі|кофт\w*|інше)\s*[!?.]*$",
    re.I,
)
_ACCESSORY = re.compile(
    r"кепк|ripstop|шапк|панам|рукавиц|\bбаф\b|ремін|окуляр",
    re.I,
)
# Meta Ads / commerce welcome — товар у outbound page echo
_PAGE_AD_PRODUCT = re.compile(
    r"новинка\s+від\s+бренд|"
    r"спеціальн\w*\s+пропозиц|"
    r"зараз\s+діє\s+знижка|"
    r"щоб\s+правильно\s+підібрати\s+розмір|"
    r"зимова\s+куртк|"
    r"флісов\w*\s+кофт|"
    r"replied\s+to\s+an\s+ad",
    re.I,
)


def product_score(text: str | None) -> int:
    t = text or ""
    best = 0
    for rx, score in _MODEL_SCORE:
        if rx.search(t):
            best = max(best, score)
    return best


def _draft_product_label(draft: dict | None) -> str:
    d = draft or {}
    items = d.get("items") or []
    item_name = ""
    if items and isinstance(items[0], dict):
        item_name = items[0].get("name") or ""
    return item_name or d.get("interest_product_name") or ""


def interest_strength(text: str | None) -> int:
    """Сила інтересу: аксесуари придушені, навіть якщо в назві є «сильні» токени."""
    t = text or ""
    sc = product_score(t)
    if _ACCESSORY.search(t) and sc < 70:
        return min(sc, 10)
    return sc


def is_weak_interest(text: str | None) -> bool:
    """Порожньо / аксесуар / майже без сигналу — можна замінити з Meta out.

    Softshell (35) навмисно НЕ weak: інакше стара реклама WOLFHART у історії
    перебивала б свідомий вибір Softshell.
    """
    t = (text or "").strip()
    if not t:
        return True
    if _ACCESSORY.search(t):
        return True
    return interest_strength(t) < 20


def _repair_stale_product_id(draft: dict) -> dict:
    """Якщо в назві WOLFHART, а id веде на інший SKU — виправити id по назві."""
    d = dict(draft or {})
    interest = d.get("interest_product_name") or ""
    items = d.get("items") or []
    item_name = ""
    pid = d.get("interest_product_id")
    if items and isinstance(items[0], dict):
        item_name = items[0].get("name") or ""
        pid = items[0].get("product_id") or pid
    label = interest if product_score(interest) >= product_score(item_name) else item_name
    if product_score(label) < 70:
        return d
    catalog_name = ""
    if pid:
        try:
            catalog_name = (db.get_catalog_product(int(pid)) or {}).get("name") or ""
        except (TypeError, ValueError):
            catalog_name = ""
    if product_score(label) <= product_score(catalog_name):
        return d
    pick = _resolve_named_from_text(label)
    if not pick:
        found = inventory.resolve_products(label, limit=5)
        rows = found.get("products") or []
        if rows:
            pick = inventory.pick_best_product(label, rows) or rows[0]
    if pick and product_score(pick.get("name") or "") >= 70:
        return apply_product_pick(d, pick, size=d.get("fit_size"))
    return d


def ensure_items_from_interest(draft: dict) -> dict:
    """Якщо є interest + розмір, але немає items — підняти в позицію замовлення."""
    d = dict(draft or {})
    if d.get("items"):
        return d
    pid = d.get("interest_product_id")
    size = d.get("fit_size")
    if not pid or not size:
        return d
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return d
    prod = db.get_catalog_product(pid_i) or {}
    cat_name = prod.get("name") or ""
    interest = d.get("interest_product_name") or ""
    # Не затирати сильнішу назву інтересу слабким SKU з каталогу
    if product_score(interest) > product_score(cat_name):
        d = _repair_stale_product_id(d)
        pid = d.get("interest_product_id") or pid
        try:
            pid_i = int(pid)
        except (TypeError, ValueError):
            return d
        prod = db.get_catalog_product(pid_i) or {}
        cat_name = prod.get("name") or interest
    d["items"] = [{
        "product_id": pid_i,
        "name": cat_name or interest,
        "price": prod.get("price"),
        "quantity": 1,
        "size": size,
    }]
    if cat_name and product_score(cat_name) >= product_score(interest):
        d["interest_product_name"] = cat_name
    return d


def sync_item_sizes(draft: dict | None, size: str | None = None) -> dict:
    """Підтягнути items[].size до fit_size (або переданого size)."""
    d = dict(draft or {})
    sz = inventory.normalize_size(size or d.get("fit_size") or "")
    if not sz:
        return d
    d["fit_size"] = sz
    items = d.get("items") or []
    changed = False
    out = []
    for it in items:
        if not isinstance(it, dict):
            out.append(it)
            continue
        row = dict(it)
        if row.get("size") != sz:
            row["size"] = sz
            changed = True
        out.append(row)
    if changed or out:
        d["items"] = out
    return d


def apply_product_pick(draft: dict | None, pick: dict, *, size: str | None = None) -> dict:
    """Записати обрану модель у interest + items (з каталогу)."""
    d = dict(draft or {})
    if not pick or not pick.get("product_id"):
        return d
    try:
        pid = int(pick["product_id"])
    except (TypeError, ValueError):
        return d
    prod = db.get_catalog_product(pid) or pick
    name = prod.get("name") or pick.get("name")
    price = prod.get("price") if prod.get("price") is not None else pick.get("price")
    d["interest_product_id"] = pid
    d["interest_product_name"] = name
    sz = inventory.normalize_size(size or d.get("fit_size") or "")
    items = d.get("items") or []
    if items and isinstance(items[0], dict):
        row = dict(items[0])
        row.update({
            "product_id": pid,
            "name": name,
            "price": price if price is not None else row.get("price"),
            "quantity": row.get("quantity") or 1,
        })
        if sz:
            row["size"] = sz
        d["items"] = [row] + list(items[1:])
    elif sz:
        d["fit_size"] = sz
        d = ensure_items_from_interest(d)
    return d


def _resolve_named_from_text(blob: str) -> dict | None:
    if not blob:
        return None
    keys = inventory.detected_model_keys(blob)
    if not keys and not _SPECIFIC_MODEL.search(blob):
        return None
    if _CATEGORY_ONLY.match(blob.strip()):
        return None
    found = inventory.resolve_products(blob, limit=5)
    rows = found.get("products") or []
    if not rows:
        return None
    pick = inventory.pick_best_product(blob, rows) or rows[0]
    if product_score(pick.get("name") or "") < 70:
        # Не піднімати generic Softshell з «куртка»
        if not keys and not _SPECIFIC_MODEL.search(blob):
            return None
        if inventory.sku_line(pick.get("name") or "") == "jacket_softshell" and "softshell" not in keys:
            return None
    return pick


def _resolve_from_page_echo(body: str) -> dict | None:
    """Товар з Meta welcome / bot «Бачу…» (іменована модель або рекламний текст)."""
    blob = (body or "").strip()
    if not blob:
        return None
    pick = _resolve_named_from_text(blob)
    if pick and not _ACCESSORY.search(pick.get("name") or ""):
        return pick
    m_out = _PRODUCT_OUT.search(blob)
    if m_out:
        found = inventory.resolve_products(m_out.group(0), limit=5)
        rows = found.get("products") or []
        if rows:
            cand = inventory.pick_best_product(m_out.group(0), rows) or rows[0]
            if cand and not _ACCESSORY.search(cand.get("name") or ""):
                return cand
    if not _PAGE_AD_PRODUCT.search(blob):
        return None
    found = inventory.resolve_products(blob, limit=5)
    rows = found.get("products") or []
    if not rows:
        return None
    cand = inventory.pick_best_product(blob, rows) or rows[0]
    if not cand or _ACCESSORY.search(cand.get("name") or ""):
        return None
    # Реклама без іменованої моделі (фліс/худі) — ок; generic Softshell лише якщо явно в тексті
    sc = product_score(cand.get("name") or "")
    if sc >= 70:
        return cand
    if sc <= 35 and _GENERIC_SOFTSHELL.search(cand.get("name") or "") and not _GENERIC_SOFTSHELL.search(blob):
        return None
    if interest_strength(cand.get("name") or "") >= 50 or _PAGE_AD_PRODUCT.search(blob):
        return cand
    return None


def should_upgrade_interest(
    current_name: str | None,
    pick: dict | None,
    *,
    force: bool = False,
    from_ad: bool = False,
) -> bool:
    """Чи замінити поточний interest сильнішим pick (нова реклама / іменована модель)."""
    if not pick or not pick.get("product_id"):
        return False
    if force:
        return True
    new_name = pick.get("name") or ""
    if _ACCESSORY.search(new_name) and not _ACCESSORY.search(current_name or ""):
        return False
    cur = (current_name or "").strip()
    cur_sc = interest_strength(cur)
    new_sc = interest_strength(new_name)
    if not cur:
        return True
    if new_sc > cur_sc:
        # ALPHA (70) → ALPHA Softshell (80) без нової реклами — не чіпати
        if cur_sc >= 70 and (new_sc - cur_sc) < 20 and not from_ad:
            return False
        return True
    # Інша лінійка з нової реклами (WOLFHART після Softshell / Softshell-штани після ALPHA)
    if (
        from_ad
        and inventory.sku_line(cur)
        and inventory.sku_line(new_name)
        and not inventory.same_sku_line(cur, new_name)
        and new_sc >= 70
    ):
        return True
    # Кепка / порожньо ← фліс або інший SKU з реклами (навіть якщо score близький)
    if is_weak_interest(cur) and new_sc >= 50:
        return True
    if is_weak_interest(cur) and not _ACCESSORY.search(new_name) and new_sc >= 35:
        return True
    return False


def latest_inbound_named_product(
    history: list[dict] | None,
    inbound_text: str | None = None,
) -> dict | None:
    """Найсвіжіша іменована модель з повідомлень клієнта (ярлик реклами теж)."""
    blobs: list[str] = []
    inbound = (inbound_text or "").strip()
    if inbound:
        blobs.append(inbound)
    for m in reversed(history or []):
        if m.get("direction") != "in":
            continue
        body = (m.get("text") or "").strip()
        if body and body not in blobs:
            blobs.append(body)
    for blob in blobs:
        pick = _resolve_named_from_text(blob)
        if pick and product_score(pick.get("name") or "") >= 70:
            return pick
    return None


def recover_interest_from_history(history: list[dict], draft: dict | None = None) -> dict:
    """Витягнути модель з найсвіжішого out («Бачу…» / Meta) якщо чернетка порожня/слабка."""
    d = dict(draft or {})
    cur_label = _draft_product_label(d)
    # Порожня чернетка або слабкий інтерес (кепка після нової реклами куртки)
    if (d.get("interest_product_id") or d.get("items")) and not is_weak_interest(cur_label):
        return d
    for m in reversed(history[-16:]):
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "").strip()
        if not body:
            continue
        pick = _resolve_from_page_echo(body)
        if not pick:
            blob = body
            m_out = _PRODUCT_OUT.search(body)
            if m_out:
                blob = m_out.group(0)
            else:
                continue
            found = inventory.resolve_products(blob, limit=5)
            rows = found.get("products") or []
            if not rows:
                continue
            pick = inventory.pick_best_product(blob, rows) or rows[0]
        if not pick:
            continue
        if d.get("interest_product_id") and not should_upgrade_interest(cur_label, pick):
            return d
        return apply_product_pick(d, pick, size=d.get("fit_size"))
    return d


def absorb_product_mention(draft: dict | None, text: str) -> dict:
    """Витягнути WOLFHART/BRAVO тощо з повідомлення клієнта (вкл. ярлик реклами)."""
    d = dict(draft or {})
    blob = (text or "").strip()
    if not blob or _CATEGORY_ONLY.match(blob):
        return d
    pick = _resolve_named_from_text(blob)
    if not pick:
        # Фоллбек: повний resolve лише якщо чернетка порожня
        if d.get("interest_product_id") or d.get("items"):
            return d
        found = inventory.resolve_products(blob, limit=5)
        rows = found.get("products") or []
        if not rows:
            return d
        pick = inventory.pick_best_product(blob, rows) or rows[0]
        if product_score(pick.get("name") or "") < 70 and not _SPECIFIC_MODEL.search(blob):
            return d
    if not pick or not pick.get("product_id"):
        return d
    cur = (
        ((d.get("items") or [{}])[0] or {}).get("name")
        if d.get("items")
        else None
    ) or d.get("interest_product_name") or ""
    # Не даунгрейдити іменовану модель до слабшої / сусідньої лінійки
    if d.get("interest_product_id") and product_score(pick.get("name")) < product_score(cur):
        return d
    if (
        d.get("interest_product_id")
        and inventory.sku_line(cur)
        and inventory.sku_line(pick.get("name") or "")
        and not inventory.same_sku_line(cur, pick.get("name") or "")
        and product_score(pick.get("name")) <= product_score(cur)
    ):
        return d
    return apply_product_pick(d, pick)


def repair_softshell_vs_named_model(draft: dict | None, history: list[dict] | None) -> dict:
    """Підняти іменовану модель / свіжу Meta-рекламу над Softshell, кепкою чи застарілим SKU.

    Дивимось і inbound (ярлик реклами клієнта), і outbound (page echo Meta / «Бачу…»).
    """
    d = dict(draft or {})
    cur_name = _draft_product_label(d)
    cur_score = interest_strength(cur_name)
    best_pick = None
    best_score = cur_score

    for m in history or []:
        if m.get("direction") != "in":
            continue
        body = (m.get("text") or "").strip()
        if not body:
            continue
        pick = _resolve_named_from_text(body)
        if not pick:
            continue
        sc = interest_strength(pick.get("name") or body)
        if sc > best_score:
            best_score = sc
            best_pick = pick

    # Outbound: лише найсвіжіший product-bearing out (Meta welcome / «Бачу…»).
    # Не скануємо всю історію — інакше стара реклама WOLFHART б'є свіжий Softshell.
    for m in reversed((history or [])[-16:]):
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "").strip()
        if not body:
            continue
        pick = _resolve_from_page_echo(body)
        if not pick:
            continue
        label_now = (best_pick.get("name") if best_pick else None) or _draft_product_label(d)
        from_ad = bool(_PAGE_AD_PRODUCT.search(body))
        if should_upgrade_interest(label_now, pick, from_ad=from_ad):
            best_pick = pick
            best_score = interest_strength(pick.get("name") or body)
        break

    if not best_pick:
        return d
    # Не чіпати, якщо клієнт сам назвав softshell і немає сильнішої моделі
    inbound_blob = "\n".join(
        (m.get("text") or "")
        for m in (history or [])
        if m.get("direction") == "in"
    )
    draft_label = _draft_product_label(d)
    if (
        _GENERIC_SOFTSHELL.search(draft_label)
        and _GENERIC_SOFTSHELL.search(inbound_blob)
        and not _SPECIFIC_MODEL.search(inbound_blob)
        and interest_strength(best_pick.get("name") or "") <= 35
    ):
        return d
    if not should_upgrade_interest(draft_label, best_pick) and not (
        _GENERIC_SOFTSHELL.search(draft_label) and best_score >= 70
    ):
        return d
    return apply_product_pick(d, best_pick, size=d.get("fit_size"))


def _reconcile_size(draft: dict, history: list[dict] | None, inbound_text: str | None) -> dict:
    d = dict(draft or {})
    pref = inventory.extract_size_preference(inbound_text or "")
    if not pref and history:
        # Беремо лише найсвіжіший явний вибір; не чіпаємо, якщо вже customer
        for m in reversed(history[-8:]):
            if m.get("direction") != "in":
                continue
            pref = inventory.extract_size_preference(m.get("text") or "")
            if pref:
                break
    if pref:
        d["fit_size"] = pref
        d["size_source"] = "customer"
        return sync_item_sizes(d, pref)
    if d.get("size_source") == "customer" and d.get("fit_size"):
        return sync_item_sizes(d, d.get("fit_size"))
    if d.get("fit_size"):
        return sync_item_sizes(d, d.get("fit_size"))
    items = d.get("items") or []
    if items and isinstance(items[0], dict) and items[0].get("size"):
        d["fit_size"] = inventory.normalize_size(str(items[0]["size"]))
    return d


def _reconcile_contacts(draft: dict, history: list[dict] | None, inbound_text: str | None) -> dict:
    from . import assist

    d = dict(draft or {})
    blobs: list[str] = []
    if inbound_text and assist.looks_like_order_details(inbound_text, history):
        blobs.append(inbound_text)
    if d.get("delivery_raw"):
        blobs.append(str(d["delivery_raw"]))
    if history:
        for m in reversed(history[-10:]):
            if m.get("direction") != "in":
                continue
            body = (m.get("text") or "").strip()
            if body and assist.looks_like_order_details(body, history):
                blobs.append(body)
    for blob in blobs:
        phone = assist.extract_phone(blob)
        if phone:
            d["phone"] = phone
        name = assist.extract_recipient_name(blob)
        if name and (assist.is_bad_recipient_name(d.get("name")) or not d.get("name")):
            d["name"] = name
        if not d.get("delivery_raw") and blob:
            d["delivery_raw"] = blob[:500]
        break  # найсвіжіший / явний блок
    # Прибрати сміттєве ім'я навіть без нового блоку
    if assist.is_bad_recipient_name(d.get("name")):
        fixed = assist.extract_recipient_name(d.get("delivery_raw") or "")
        if fixed:
            d["name"] = fixed
        else:
            d.pop("name", None)
    return d


def reconcile_draft(
    draft: dict | None,
    history: list[dict] | None = None,
    *,
    inbound_text: str | None = None,
) -> dict:
    """Самовідновлення чернетки: товар → розмір → контакти → items.

    Правила авторитету:
    - товар: іменована модель з inbound (реклама) > поточна > bot «Бачу…» > категорія
    - розмір: явна літера клієнта > fit_size > size в items
    - контакти: валідний ПІБ/тел з delivery_raw / inbound; сміття викидаємо
    """
    history = history or []
    d = dict(draft or {})

    # 1) Товар з поточного inbound + усієї історії inbound + outbound Meta/bot
    if inbound_text:
        d = absorb_product_mention(d, inbound_text)
    for m in history[-16:]:
        if m.get("direction") == "in" and (m.get("text") or "").strip():
            d = absorb_product_mention(d, m.get("text") or "")
    d = repair_softshell_vs_named_model(d, history)
    # Порожня чернетка АБО слабкий інтерес (кепка) при сильній моделі в out
    if (not d.get("interest_product_id") and not d.get("items")) or is_weak_interest(
        _draft_product_label(d)
    ):
        d = recover_interest_from_history(history, d)
    # Свіжий ярлик клієнта важливіший за стару сильнішу модель у історії
    # (січневий WOLFHART не має перебивати вчорашні штани ALPHA).
    latest = latest_inbound_named_product(history, inbound_text)
    if latest:
        cur_label = _draft_product_label(d)
        cur_line = inventory.sku_line(cur_label)
        new_line = inventory.sku_line(latest.get("name") or "")
        if cur_line and new_line and cur_line != new_line:
            d = apply_product_pick(d, latest, size=d.get("fit_size"))
        elif not d.get("interest_product_id") and not d.get("items"):
            d = apply_product_pick(d, latest, size=d.get("fit_size"))

    # 2) Розмір
    d = _reconcile_size(d, history, inbound_text)

    # 3) Контакти
    d = _reconcile_contacts(d, history, inbound_text)

    # 4) Items з interest + ремонт застарілого product_id
    d = _repair_stale_product_id(d)
    d = ensure_items_from_interest(d)
    d = sync_item_sizes(d)
    d = _repair_stale_product_id(d)

    # Ціна з каталогу, якщо позиція є (після ремонту id)
    items = d.get("items") or []
    if items and isinstance(items[0], dict) and items[0].get("product_id"):
        try:
            prod = db.get_catalog_product(int(items[0]["product_id"])) or {}
        except (TypeError, ValueError):
            prod = {}
        if prod.get("price"):
            items[0]["price"] = prod["price"]
        if prod.get("name"):
            items[0]["name"] = prod["name"]
            d["interest_product_name"] = prod["name"]
            d["interest_product_id"] = items[0]["product_id"]
        d["items"] = items
    return d


def sync_draft_product(conv_id: int, history: list[dict] | None = None) -> dict:
    """Оновити чернетку через reconcile і зберегти."""
    history = history if history is not None else db.list_messages(conv_id, limit=24)
    draft = db.get_draft(conv_id)
    inbound = None
    for m in reversed(history[-6:]):
        if m.get("direction") == "in" and (m.get("text") or "").strip():
            inbound = m.get("text")
            break
    draft = reconcile_draft(draft, history, inbound_text=inbound)
    return db.save_draft(conv_id, draft)


def reconcile_and_save(
    conv_id: int,
    draft: dict | None = None,
    history: list[dict] | None = None,
    *,
    inbound_text: str | None = None,
) -> dict:
    history = history if history is not None else db.list_messages(conv_id, limit=24)
    base = draft if draft is not None else db.get_draft(conv_id)
    healed = reconcile_draft(base, history, inbound_text=inbound_text)
    return db.save_draft(conv_id, healed)


def order_in_progress(draft: dict | None) -> bool:
    """Клієнт уже в оформленні (контакти / оплата / підтвердження)."""
    d = draft or {}
    if d.get("payment_notified") or d.get("order_confirmed") or d.get("order_thanks_sent"):
        return True
    if d.get("phone") and (d.get("items") or d.get("interest_product_id")):
        return True
    if d.get("delivery_raw") and (d.get("items") or d.get("interest_product_id") or d.get("fit_size")):
        return True
    return False


def is_manager_order_lock(text: str) -> bool:
    """Менеджер вручну в Meta: вибачення за бота / підтвердження (без ТТН)."""
    t = (text or "").strip().lower()
    if not t:
        return False
    return bool(re.search(
        r"замовлення\s+прийнял|"
        r"замовлення\s+оформлен|"
        r"зараз\s+оформ|"
        r"оформлю\s+замовлен|"
        r"завтра\s+відправим|"
        r"відправимо\s+вам\s*ттн|"
        r"вибачте[,\s].{0,40}бот|"
        r"це\s+бот|"
        r"не\s+звертайте\s+уваг|"
        r"менеджер\s+підтверд",
        t,
        re.I,
    ))
