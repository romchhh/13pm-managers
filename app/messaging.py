"""Кнопки та quick replies для Messenger / Instagram."""
from __future__ import annotations

import re

from .config import cfg

_BTN_TITLE_MAX = 20
# Ліміт підпису кнопки в Messenger/Instagram — 20 символів.
SIZE_HELP_TITLE = "Підібрати мій розмір"
SIZE_HELP_PAYLOAD = "SIZE_HELP"
_SIZE_LABEL = re.compile(r"^(?:xs|s|m|l|xl|xxl|2xl|3xl|4xl)$", re.I)


def clip_title(title: str | None, fallback: str = "Відкрити") -> str:
    s = (title or "").strip() or fallback
    if len(s) <= _BTN_TITLE_MAX:
        return s
    return s[: _BTN_TITLE_MAX - 1] + "…"


def normalize_buttons(buttons: list[dict] | None) -> list[dict]:
    out = []
    for raw in buttons or []:
        kind = (raw.get("type") or "web_url").lower()
        if kind == "url":
            kind = "web_url"
        if kind == "web_url" and raw.get("url"):
            out.append({
                "type": "web_url",
                "title": clip_title(raw.get("title"), "Відкрити"),
                "url": str(raw["url"]).strip(),
            })
        elif kind == "postback" and raw.get("title"):
            out.append({
                "type": "postback",
                "title": clip_title(raw.get("title"), "ОК"),
                "payload": (raw.get("payload") or raw.get("title") or "OK")[:900],
            })
        if len(out) >= 3:
            break
    unique = []
    seen = set()
    for button in out:
        key = (button.get("type"), button.get("url") or button.get("payload") or button.get("title"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(button)
    return unique


def _is_size_choice(item: dict) -> bool:
    title = (item.get("title") or "").strip().lower()
    payload = str(item.get("payload") or "")
    if _SIZE_LABEL.match(title):
        return True
    return payload.startswith("SIZE_") and payload != SIZE_HELP_PAYLOAD


def with_size_help(items: list[dict] | None) -> list[dict]:
    """Поруч із варіантами розміру завжди є кнопка підбору."""
    rows = [item for item in (items or []) if isinstance(item, dict)]
    if not any(_is_size_choice(item) for item in rows):
        return rows
    if any(str(item.get("payload") or "") == SIZE_HELP_PAYLOAD for item in rows):
        return rows
    return rows + [{"title": SIZE_HELP_TITLE, "payload": SIZE_HELP_PAYLOAD}]


def normalize_quick_replies(items: list[dict] | None) -> list[dict]:
    out = []
    seen: set[str] = set()
    for raw in with_size_help(items):
        title = raw.get("title")
        if not title:
            continue
        payload = (raw.get("payload") or title)[:900]
        key = payload or title
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "title": clip_title(title, "…"),
            "payload": payload,
        })
        if len(out) >= 13:
            break
    return out


_PRODUCT_URL = re.compile(r"https?://(?:www\.)?13pm\.com\.ua/product/\S+", re.I)
_PAY_URL = re.compile(r"https?://\S*(?:monobank|pay\.mono|invoice)\S*", re.I)
_CATALOG_URL = re.compile(r"https?://(?:www\.)?13pm\.com\.ua/catalog\S*", re.I)


def _strip_urls(text: str, urls: list[str]) -> str:
    for url in urls:
        text = text.replace(url, "")
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def enrich_reply(text: str, draft: dict | None = None) -> tuple[str, list[dict], list[dict]]:
    """Витягує посилання з тексту в кнопки; додає quick replies за контекстом."""
    draft = draft or {}
    buttons: list[dict] = []
    quick: list[dict] = []
    removed: list[str] = []
    t = (text or "").strip()

    pay = (draft.get("payment_url") or "").strip()
    pay_in_text = pay and pay in t
    # Кнопку Mono лише коли реально шлемо оплату — не через «діє післяплата» у size_ok
    asking_pay_now = bool(
        re.search(
            r"оплатити|посилання\s+на\s+оплат|monobank|повна\s+оплата\s+онлайн|"
            r"ось\s+повна\s+оплата|\bPAY_FULL\b",
            t,
            re.I,
        )
    )
    if pay and (pay_in_text or asking_pay_now):
        if not any(b.get("url") == pay for b in buttons):
            buttons.append({"type": "web_url", "title": "Оплатити 💳", "url": pay})
        if pay_in_text:
            removed.append(pay)

    for m in _PAY_URL.finditer(t):
        url = m.group(0).rstrip(".,);]")
        if not any(b.get("url") == url for b in buttons):
            buttons.append({"type": "web_url", "title": "Оплатити 💳", "url": url})
        removed.append(m.group(0))

    for m in _PRODUCT_URL.finditer(t):
        url = m.group(0).rstrip(".,);]")
        if any(b.get("url") == url for b in buttons):
            continue
        n = sum(1 for b in buttons if b.get("type") == "web_url")
        title = "На сайт" if n == 0 else f"Товар {n + 1}"
        buttons.append({"type": "web_url", "title": title, "url": url})
        removed.append(m.group(0))

    for m in _CATALOG_URL.finditer(t):
        url = m.group(0).rstrip(".,);]")
        if not any(b.get("url") == url for b in buttons):
            buttons.append({"type": "web_url", "title": "Каталог 13pm", "url": url.rstrip("/") or f"{cfg.site_url}/catalog"})
        removed.append(m.group(0))

    t = _strip_urls(t, removed)

    # Кнопки PAY_* лише коли реально просимо ОБРАТИ спосіб — не через згадку «діє післяплата».
    asking_pay_choice = bool(
        re.search(
            r"спосіб\s+оплат|оберіть\s+(?:зручний\s+)?спосіб|як\s+оплат|"
            r"обрати\s+оплат|залишилось\s+обрати|"
            r"онлайн\s+(?:зараз\s+)?або\s+післяплат|"
            r"онлайн\s+оплат\w*.{0,40}післяплат|післяплат\w*.{0,40}онлайн|"
            r"\bPAY_FULL\b|\bPAY_COD\b",
            t,
            re.I,
        )
    )
    if asking_pay_choice:
        has_pay = {b.get("payload") for b in buttons if b.get("type") == "postback"}
        if "PAY_FULL" not in has_pay and len(buttons) < 3:
            buttons.append({"type": "postback", "title": "Онлайн оплата", "payload": "PAY_FULL"})
        if "PAY_COD" not in has_pay and len(buttons) < 3:
            buttons.append({"type": "postback", "title": "Післяплата", "payload": "PAY_COD"})

    # Якщо вже є кнопки-посилання — не додаємо QR (друге повідомлення їх збиває).
    if not any(b.get("type") == "web_url" for b in buttons):
        if re.search(r"(беру\?|підтвердж|все\s+вірно|оформлю\?)", t, re.I):
            quick.extend([
                {"title": "Так ✅", "payload": "ORDER_CONFIRM_YES"},
                {"title": "Змінити", "payload": "ORDER_CONFIRM_EDIT"},
            ])
        elif re.search(r"який\s+(колір|розмір)|обери\s+розмір", t, re.I):
            quick.extend([
                {"title": "S", "payload": "SIZE_S"},
                {"title": "M", "payload": "SIZE_M"},
                {"title": "L", "payload": "SIZE_L"},
                {"title": "XL", "payload": "SIZE_XL"},
                {"title": SIZE_HELP_TITLE, "payload": SIZE_HELP_PAYLOAD},
            ])
        elif (
            re.search(r"як[иі]\w*\s+розмір|обері\w*\s+розмір", t, re.I)
            or len(set(re.findall(r"\b(XS|S|M|L|XL|XXL|2XL|3XL|4XL)\b", t, re.I))) >= 2
        ):
            quick.append({"title": SIZE_HELP_TITLE, "payload": SIZE_HELP_PAYLOAD})
        elif re.search(r"штани,\s*куртк|що саме цікавить|що дивимось|яку модель оформлюємо", t, re.I):
            from . import style as style_mod
            # Не дублювати, якщо PRODUCT_QUICK уже передали ззовні
            have = {str(q.get("payload") or "") for q in quick}
            for q in style_mod.PRODUCT_QUICK:
                if str(q.get("payload") or "") not in have:
                    quick.append(q)

    return t, normalize_buttons(buttons)[:3], normalize_quick_replies(quick)


def interactive_attachment(buttons: list[dict] | None, quick_replies: list[dict] | None) -> dict | None:
    btns = normalize_buttons(buttons)
    qr = normalize_quick_replies(quick_replies)
    if not btns and not qr:
        return None
    return {"type": "interactive", "buttons": btns, "quick_replies": qr}