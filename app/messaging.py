"""Кнопки та quick replies для Messenger / Instagram."""
from __future__ import annotations

import re

from .config import cfg

_BTN_TITLE_MAX = 20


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
    return out


def normalize_quick_replies(items: list[dict] | None) -> list[dict]:
    out = []
    for raw in items or []:
        title = raw.get("title")
        if not title:
            continue
        out.append({
            "title": clip_title(title, "…"),
            "payload": (raw.get("payload") or title)[:900],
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
    pay_context = pay and re.search(r"(оплат|сума|грн|замовлен|рахунок|mono)", t, re.I)
    if pay and (pay_in_text or pay_context):
        if not any(b.get("url") == pay for b in buttons):
            buttons.append({"type": "web_url", "title": "Оплатити 💳", "url": pay})
        if pay_in_text:
            removed.append(pay)
        # Без окремого QR-повідомлення — воно збиває кнопки в чаті.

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

    # Якщо вже є кнопки-посилання — не додаємо QR (друге повідомлення їх збиває).
    if not buttons:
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
            ])

    return t, normalize_buttons(buttons), normalize_quick_replies(quick)


def interactive_attachment(buttons: list[dict] | None, quick_replies: list[dict] | None) -> dict | None:
    btns = normalize_buttons(buttons)
    qr = normalize_quick_replies(quick_replies)
    if not btns and not qr:
        return None
    return {"type": "interactive", "buttons": btns, "quick_replies": qr}