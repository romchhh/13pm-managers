"""AI-менеджер 13pm: OpenAI + інструменти каталогу, оплати і ТТН."""
from __future__ import annotations

import json
import logging
import re
import time

from . import agent_tools, catalog, crm, db, guardrails, handoff, inventory, knowledge, messaging, meta, nova, prompts, shop, sizing, style
from .config import cfg

log = logging.getLogger("agent")
_notify = None
_IMG_MD = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_IMG_URL = re.compile(
    r"https?://\S+(?:/api/images/|/uploads/|\.(?:jpe?g|png|webp|gif))(?:\?\S*)?",
    re.I,
)
_PRICE_RE = re.compile(r"(\d{2,6})\s*грн", re.I)
_PCT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_PHOTO_LIE = re.compile(r"[^.!\n]*(?:скинув|надіслав|відправив)[^.!\n]*фото[^.!\n]*[.!]?", re.I)


def set_notify(fn) -> None:
    global _notify
    _notify = fn


def _plain(text: str) -> str:
    text = _IMG_MD.sub("", text or "")
    text = _IMG_URL.sub("", text)
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"(?m)^#+\s*", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


async def _product_image_urls(product: dict) -> list[str]:
    urls = [u for u in (product.get("images") or []) if isinstance(u, str) and u.startswith("http")]
    if urls:
        return urls
    try:
        remote = await shop.product_details(int(product["id"]))
        prod = (remote.get("product") if isinstance(remote, dict) else None) or {}
        media = prod.get("media") or {}
        items = media.get("items") if isinstance(media, dict) else media
        for it in items or []:
            u = it.get("url") if isinstance(it, dict) else None
            if isinstance(u, str) and u.startswith("http"):
                urls.append(u)
    except Exception:
        log.exception("remote images %s", product.get("id"))
    return urls


async def _send_photo(conv: dict, url: str, title: str) -> str:
    fresh = db.get_conversation(conv["id"]) or conv
    msg = db.add_message(
        conv["id"], "out", "bot", "",
        status="pending",
        attachments=[{"type": "image", "url": url, "name": title or "Фото"}],
    )
    try:
        mid = await meta.send_remote_image(
            fresh["channel"], fresh["external_id"], url, fresh.get("last_user_message_at"),
        )
        if msg:
            db.set_message_result(msg["id"], "sent", mid=mid)
        return mid or ""
    except Exception as e:
        if msg:
            db.set_message_result(msg["id"], "failed", error=str(e)[:300])
        raise
    finally:
        if _notify:
            _notify(conv["id"])


async def _send_customer_message(
    conv: dict,
    text: str,
    *,
    buttons: list[dict] | None = None,
    quick_replies: list[dict] | None = None,
    drop_on_fail: bool = False,
    allow_duplicate_cta: bool = False,
) -> dict:
    from . import automation

    fresh = db.get_conversation(conv["id"]) or conv
    if (fresh.get("mode") or "bot") != "bot":
        log.info("skip send: mode=%s conv=%s", fresh.get("mode"), fresh["id"])
        return {"ok": False, "skipped": True, "reason": "mode_human"}
    # Після debounce 5–10с — освіжити вікно 24h з реального inbound
    healed = db.refresh_last_user_message_at(fresh["id"])
    fresh = db.get_conversation(conv["id"]) or fresh
    last_user_ts = healed or fresh.get("last_user_message_at")
    if meta.window_status(last_user_ts) == "closed":
        log.warning("skip send: window closed conv=%s", fresh["id"])
        return {"ok": False, "skipped": True, "reason": "window_closed"}
    hist_guard = db.list_messages(fresh["id"], limit=16)
    if automation.page_or_manager_replied_after_inbound(hist_guard):
        log.info("skip send: page/manager already replied conv=%s", fresh["id"])
        return {"ok": False, "skipped": True, "reason": "manager_replied"}

    text = guardrails.finalize_output(text or "")
    if not (text or "").strip() and not buttons and not quick_replies:
        log.info("skip send: empty body conv=%s", fresh["id"])
        return {"ok": False, "skipped": True, "reason": "empty"}
    # Антидубль: Meta Ads / попередній бот уже питали зріст або оплату
    probe = text or ""
    if buttons:
        for b in buttons:
            if str(b.get("payload") or "") in ("PAY_FULL", "PAY_COD"):
                probe += " спосіб оплати PAY_FULL"
                break
    if not allow_duplicate_cta and automation.should_skip_duplicate_cta(fresh["id"], probe):
        log.info("skip duplicate CTA conv=%s: %s", fresh["id"], (text or "")[:80])
        return {"ok": True, "skipped": True, "reason": "duplicate_cta"}
    if automation.cta_kind(probe) == "size_ask":
        automation.mark_size_asked(fresh["id"])
    body, btns, qr = messaging.enrich_reply(text, db.get_draft(conv["id"]))
    btns = messaging.normalize_buttons((btns or []) + list(buttons or []))[:3]
    qr = messaging.normalize_quick_replies((qr or []) + list(quick_replies or []))[:13]
    # Якщо enrich додав PAY_* — теж не дублювати
    if any(str(b.get("payload") or "") in ("PAY_FULL", "PAY_COD") for b in btns):
        if not allow_duplicate_cta and automation.should_skip_duplicate_cta(fresh["id"], body + " PAY_FULL"):
            log.info("skip duplicate pay buttons conv=%s", fresh["id"])
            return {"ok": True, "skipped": True, "reason": "duplicate_pay"}
    att = []
    ia = messaging.interactive_attachment(btns, qr)
    if ia:
        att = [ia]
    msg = db.add_message(
        conv["id"], "out", "bot", body or "",
        status="pending", attachments=att,
    )
    # Після постановки в чергу — прапорець у draft для наступних ходів
    if any(str(b.get("payload") or "") in ("PAY_FULL", "PAY_COD") for b in btns):
        try:
            d = db.get_draft(fresh["id"])
            d["payment_choice_sent"] = True
            db.save_draft(fresh["id"], d)
        except Exception:
            pass
    try:
        mid = await meta.send_rich_message(
            fresh["channel"], fresh["external_id"], body or "",
            buttons=btns, quick_replies=qr,
            last_user_ts=last_user_ts,
        )
        if msg:
            db.set_message_result(msg["id"], "sent", mid=mid)
    except Exception as e:
        err = str(e)
        # Закрите вікно / тимчасові Meta-збої — не смітимо «Не надіслано» в стрічці
        drop = drop_on_fail or ("вікно відповіді закрите" in err.lower())
        if msg:
            if drop:
                db.delete_message(msg["id"])
            else:
                db.set_message_result(msg["id"], "failed", error=err[:300])
        return {"ok": False, "error": err, "dropped": bool(drop)}
    finally:
        if _notify:
            _notify(conv["id"])
    return {"ok": True, "text": body, "buttons": btns, "quick_replies": qr, "message_id": msg["id"] if msg else None}


def agent_params() -> dict:
    """Параметри генерації з налаштувань. Межі не дають зіпсувати виклик моделі."""
    raw = db.get_settings().get("agent") or {}

    def num(key: str, default: float, lo: float, hi: float) -> float:
        try:
            value = float(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    def integ(key: str, default: int, lo: int, hi: int) -> int:
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    name = str(raw.get("name") or "Максим").strip()[:40] or "Максим"
    model = str(raw.get("model") or "").strip() or cfg.openai_model
    return {
        "name": name,
        "model": model[:80],
        "temperature": num("temperature", 0.2, 0, 1.3),
        "top_p": num("top_p", 0.9, 0.1, 1),
        "max_tokens": integ("max_tokens", 380, 80, 900),
        "presence_penalty": num("presence_penalty", 0.1, -2, 2),
        "frequency_penalty": num("frequency_penalty", 0.2, -2, 2),
        "memory_messages": integ("memory_messages", 12, 4, 28),
        "memory_enabled": bool(raw.get("memory_enabled", True)),
        "max_tool_loops": integ("max_tool_loops", 6, 2, 10),
        "input_guardrails": bool(raw.get("input_guardrails", True)),
        "stage_tool_filter": bool(raw.get("stage_tool_filter", True)),
    }


def _completion_kwargs(model: str, *, max_tokens: int, temperature: float | None = None, top_p: float | None = None) -> dict:
    """gpt-5/6 не приймають temperature. Для директа — без довгого reasoning."""
    name = (model or "").lower()
    reasoning = name.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))
    if reasoning:
        effort = "none" if name.startswith("gpt-5") else "low"
        return {"max_completion_tokens": max_tokens, "reasoning_effort": effort}
    kw: dict = {"max_tokens": max_tokens}
    if temperature is not None:
        kw["temperature"] = temperature
    if top_p is not None:
        kw["top_p"] = top_p
    return kw


def system_prompt(params: dict) -> str:
    body = prompts.SYSTEM.format(
        name=params["name"],
        shop=cfg.business_name,
        site=cfg.site_url,
        voice=style.system_voice_block(),
    )
    return f"{body}\n{prompts.policy_footer()}"


async def _refresh_memory(client, params: dict, conv_id: int, history: list[dict]) -> str:
    """Стискає стару переписку в коротку пам'ять. Свіжі репліки лишаються як є."""
    mem = db.get_agent_memory(conv_id)
    window = params["memory_messages"]
    older = history[:-window] if len(history) > window else []
    summary = mem.get("summary") or ""
    until = int(mem.get("until_id") or 0)
    pending = [m for m in older if int(m.get("id") or 0) > until]
    if pending and (not summary or len(pending) >= 4):
        lines = []
        for item in pending[-12:]:
            who = "Клієнт" if item.get("direction") == "in" else params["name"]
            body = (item.get("text") or "").strip()
            if body:
                lines.append(f"{who}: {body[:220]}")
        if lines:
            try:
                resp = await client.chat.completions.create(
                    model=params["model"],
                    **_completion_kwargs(params["model"], max_tokens=160, temperature=0),
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Стисни переписку магазину в 3 короткі речення українською. "
                                "Лише факти: що дивився, розмір, місто, домовленість. Ціни не додавай."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (("Було: " + summary + "\n\n") if summary else "") + "\n".join(lines),
                        },
                    ],
                )
                fresh = _plain(resp.choices[0].message.content or "")
                if fresh:
                    summary = fresh[:600]
                    db.save_agent_memory(conv_id, summary, int(older[-1].get("id") or until))
            except Exception:
                log.exception("memory summary")
    if not summary:
        return ""
    return "Пам'ять попередньої розмови, не джерело цін: " + summary

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "react",
            "description": "Поставити реакцію на останнє повідомлення клієнта. Один раз на повідомлення.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reaction": {
                        "type": "string",
                        "enum": ["love", "like", "wow", "haha", "sad"],
                    },
                },
                "required": ["reaction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "handoff_human",
            "description": "Ескалація в внутрішню чергу (клієнту пише код сам). У повідомленні клієнту НЕ згадуй бота, AI чи «живого менеджера» — пиши від магазину. Викликай при опті, скарзі, браку, поверненні, розмірі >4XL, індивідуальному замовленні або якщо клієнт сам просить людину. Не через збій оплати і не замість відповіді з бази знань.",
            "parameters": {
                "type": "object",
                "properties": {"reason": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_customer_message",
            "description": "Повідомлення з кнопками (посилання) і/або quick replies. Для оплати, сайту, підтвердження, розмірів.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "buttons": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {"type": "string", "enum": ["web_url", "postback"]},
                                "title": {"type": "string"},
                                "url": {"type": "string"},
                                "payload": {"type": "string"},
                            },
                            "required": ["title"],
                        },
                    },
                    "quick_replies": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "payload": {"type": "string"},
                            },
                            "required": ["title"],
                        },
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_product_photos",
            "description": (
                "Надіслати фото товарів файлами. Перед кожним товаром сам пише підпис "
                "«Назва — ціна грн». Викликай коли клієнт просить фото або порівнює моделі."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                    "per_product": {
                        "type": "integer",
                        "description": "Скільки фото кожного товару. За замовчуванням 1, максимум 2.",
                    },
                },
                "required": ["product_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_products",
            "description": "Знайти товар за назвою/моделлю (Bravo, Delta, куртка wolfhart). Повертає product_id і розміри в наявності.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_products_by_size",
            "description": "Які товари є в конкретному розмірі (наприклад L). Опційно обмеж запитом «штани», «куртка».",
            "parameters": {
                "type": "object",
                "properties": {
                    "size": {"type": "string"},
                    "query": {"type": "string"},
                },
                "required": ["size"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_size",
            "description": "Підібрати розмір 13pm за зростом і вагою або українським розміром, як менеджери в чаті. Викликай щойно клієнт дав заміри.",
            "parameters": {
                "type": "object",
                "properties": {
                    "height_cm": {"type": "integer"},
                    "weight_kg": {"type": "integer"},
                    "ua_size": {"type": "integer", "description": "Український розмір 46–60, якщо назвав його"},
                    "text": {"type": "string", "description": "Сире повідомлення клієнта, якщо зручніше розпарсити з нього"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "База знань магазину і каталог: доставка, оплата, повернення, розмір, опт, контакти, знижки, а також товари за назвою, тканиною чи кольором. Для точної наявності розміру далі check_stock.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_size_chart",
            "description": (
                "Розмірна сітка в см для моделі 13pm (WOLFHART, Zulu, Olive, Charlie, Alpha Softshell, штани). "
                "Викликай коли клієнт просить сітку, обхвати, довжину рукава/кроку. "
                "Можна передати size, щоб показати лише один розмір."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Назва моделі або товар"},
                    "size": {"type": "string", "description": "Опційно: S–4XL / XXL"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "product_details",
            "description": "Повна картка товару за числовим id.",
            "parameters": {
                "type": "object",
                "properties": {"product_id": {"type": "integer"}},
                "required": ["product_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_stock",
            "description": "Точна наявність по product_id і розміру. Поле can_order — чи можна оформлювати.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "integer"},
                    "size": {"type": "string"},
                    "quantity": {"type": "integer"},
                },
                "required": ["product_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Знайти замовлення клієнта за телефоном або номером.",
            "parameters": {
                "type": "object",
                "properties": {
                    "phone": {"type": "string"},
                    "order": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "np_cities",
            "description": "Пошук міста Нової Пошти.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "np_warehouses",
            "description": "Відділення Нової Пошти в місті (city_ref з np_cities). Опційно query — номер або вулиця.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city_ref": {"type": "string"},
                    "query": {"type": "string"},
                },
                "required": ["city_ref"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_draft",
            "description": "Зберегти чернетку замовлення: товари, ПІБ, телефон, місто і відділення.",
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "product_id": {"type": "integer"},
                                "name": {"type": "string"},
                                "size": {"type": "string"},
                                "quantity": {"type": "integer"},
                                "price": {"type": "integer"},
                            },
                            "required": ["product_id", "quantity"],
                        },
                    },
                    "name": {"type": "string"},
                    "phone": {"type": "string"},
                    "city_ref": {"type": "string"},
                    "city_name": {"type": "string"},
                    "warehouse_ref": {"type": "string"},
                    "warehouse_name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_payment",
            "description": "Створити замовлення після вибору способу оплати клієнтом: full (онлайн) або cod (післяплата). Сам надсилає одне повідомлення. Не викликай, поки клієнт не обрав спосіб.",
            "parameters": {
                "type": "object",
                "properties": {
                    "confirm": {"type": "boolean"},
                    "method": {"type": "string", "enum": ["full", "cod"]},
                },
                "required": ["confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_ttn",
            "description": "Створити ТТН Нової Пошти. Лише якщо клієнт явно підтвердив відправку і дані доставки вже в чернетці.",
            "parameters": {
                "type": "object",
                "properties": {"confirm": {"type": "boolean"}},
                "required": ["confirm"],
            },
        },
    },
]


def _trim(data, limit: int = 3500) -> str:
    raw = json.dumps(data, ensure_ascii=False, default=str)
    if len(raw) > limit:
        return raw[:limit] + "…"
    return raw


def _lock_catalog_item(raw: dict) -> tuple[dict | None, str | None]:
    """Ціна і назва тільки з каталогу. Модель не має права підставити свою суму."""
    try:
        pid = int(raw.get("product_id"))
    except (TypeError, ValueError):
        return None, "немає product_id з каталогу"
    local = db.get_catalog_product(pid)
    if not local:
        return None, f"товар {pid} немає в каталозі"
    try:
        qty = int(raw.get("quantity") or 1)
    except (TypeError, ValueError):
        qty = 1
    qty = min(max(qty, 1), 20)
    item = {
        "product_id": pid,
        "name": local.get("name"),
        "price": int(local.get("price") or 0),
        "quantity": qty,
    }
    if raw.get("size"):
        item["size"] = inventory.normalize_size(str(raw["size"]))
    if item["price"] <= 0:
        return None, f"у {item['name']} немає ціни в каталозі"
    return item, None


def _merge_draft(conv_id: int, patch: dict) -> dict:
    from . import assist, draft_ops

    draft = db.get_draft(conv_id)
    for key, val in patch.items():
        if val is None or val == "":
            continue
        draft[key] = val
    if patch.get("phone"):
        phone = assist.extract_phone(str(patch["phone"]))
        if not phone:
            digits = shop.normalize_phone(str(patch["phone"]))
            if len(digits) == 12 and digits.startswith("380"):
                phone = digits
            elif len(digits) == 10 and digits.startswith("0"):
                phone = "38" + digits
        if phone:
            draft["phone"] = phone
        else:
            draft.pop("phone", None)
    if patch.get("name") and assist.is_bad_recipient_name(str(patch["name"])):
        draft.pop("name", None)
    # Не дати LLM зберегти items без sync розміру / сміттєвий ПІБ
    history = db.list_messages(conv_id, limit=24)
    draft = draft_ops.reconcile_draft(draft, history)
    return db.save_draft(conv_id, draft)


async def _save_draft(conv_id: int, patch: dict) -> dict:
    notes: list[str] = []
    items = patch.get("items")
    fit_size = (db.get_draft(conv_id).get("fit_size") or patch.get("fit_size") or "").strip() or None
    if isinstance(items, list) and items:
        clean = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            if fit_size and not raw.get("size"):
                raw = dict(raw)
                raw["size"] = fit_size
            locked, err = _lock_catalog_item(raw)
            if err or not locked:
                notes.append(err or "позиція відхилена")
                continue
            if not locked.get("size") and fit_size:
                locked["size"] = fit_size
            if not locked.get("size"):
                notes.append(f"{locked.get('name') or 'товар'}: немає розміру — спочатку suggest_size / fit_size")
                continue
            stock = await inventory.check_stock(locked["product_id"], locked["size"], locked["quantity"])
            if not stock.get("can_order"):
                notes.append(
                    f"{locked['name']} {locked['size']}: не додано, can_order=false, "
                    f"доступно {stock.get('available_units')}"
                )
                continue
            if stock.get("verified") is False:
                notes.append(f"{locked['name']}: залишок лише з кешу, сайт не підтвердив")
            clean.append(locked)
        if not clean:
            return {
                "ok": False,
                "error": "; ".join(notes) or "Жодна позиція не з каталогу",
                "say": "Не кажи, що товар додано в замовлення.",
            }
        patch = dict(patch)
        patch["items"] = clean
    elif "items" in patch:
        patch = {k: v for k, v in patch.items() if k != "items"}
    draft = _merge_draft(conv_id, patch)
    return {
        "ok": True,
        "draft": draft,
        "notes": notes,
        "say": "Ціни зафіксовано з каталогу. Клієнту називай тільки ці price.",
    }


async def _live_price(product_id: int, fallback: int) -> int:
    try:
        remote = await shop.product_details(product_id)
    except Exception:
        return fallback
    prod = remote.get("product") if isinstance(remote, dict) else None
    if isinstance(prod, dict) and prod.get("price") is not None:
        try:
            price = int(prod["price"])
        except (TypeError, ValueError):
            return fallback
        if price > 0:
            return price
    return fallback


_NP_CITY_KNOWN = re.compile(
    r"(?:м\.?\s*|місто\s+)?"
    r"(київ|львів|одеса|дніпро|харків|запоріжжя|вінниця|полтава|"
    r"чернігів|черкаси|суми|рівне|луцьк|тернопіль|івано[\-\s]?франківськ|"
    r"ужгород|хмельницьк\w*|кривий\s+ріг|миколаїв|херсон|житомир|"
    r"кропивницьк\w*|камянськ\w*|біла\s+церква|бровар\w*|ірпін\w*)",
    re.I,
)
_NP_WH_NUM = re.compile(
    r"(?:відділен\w*|отд\.?|№|пошт[аиу])\s*(?:нової\s+пошт\w*\s*)?[:=]?\s*№?\s*(\d{1,4})"
    r"|нової\s+пошт\w*\s*(?:відділен\w*\s*)?№?\s*(\d{1,4})",
    re.I,
)


def _np_city_query_from_raw(raw: str, draft: dict | None = None) -> str:
    """Місто з delivery_raw — спочатку відомі міста, ніколи не брати ПІБ (Зінченко→Зінченкове)."""
    raw = raw or ""
    m = _NP_CITY_KNOWN.search(raw)
    if m:
        return m.group(1).strip()
    # «м. Назва» / «місто Назва» — лише з префіксом, щоб не хапати прізвище
    m2 = re.search(
        r"(?:^|[\s,;])(?:м\.|місто)\s*([А-ЯІЇЄҐA-Z][а-яіїєґa-zʼ']{2,})",
        raw,
        re.I,
    )
    if m2:
        cand = m2.group(1).strip()
        name = ((draft or {}).get("name") or "").lower()
        if cand.lower() not in name and not name.startswith(cand.lower()):
            return cand
    return ""


async def _resolve_np_from_draft(draft: dict) -> dict:
    """Якщо city_ref/warehouse_ref порожні або сміття — підтягнути з delivery_raw через НП."""
    city_ref = (draft.get("city_ref") or "").strip()
    wh_ref = (draft.get("warehouse_ref") or "").strip()
    raw = (draft.get("delivery_raw") or "").strip()
    city_name = (draft.get("city_name") or "").strip()
    # Сміттєві плейсхолдери / хибне місто з прізвища (с. Зінченкове…)
    if len(city_ref) < 8:
        city_ref = ""
    if len(wh_ref) < 8:
        wh_ref = ""
    bad_city = bool(
        re.search(r"\bс\.\s|р-н|область|обл\.", city_name, re.I)
        and not _NP_CITY_KNOWN.search(city_name)
    )
    if bad_city:
        city_ref = ""
        draft.pop("city_ref", None)
        draft.pop("city_name", None)
    if city_ref and wh_ref:
        draft["city_ref"] = city_ref
        draft["warehouse_ref"] = wh_ref
        return draft
    if not raw:
        return draft
    city_q = _np_city_query_from_raw(raw, draft)
    wh_q = None
    m_wh = _NP_WH_NUM.search(raw)
    if m_wh:
        wh_q = next((g for g in m_wh.groups() if g), None)
    try:
        if (not city_ref) and city_q:
            cities = await shop.np_cities(city_q)
            rows = cities.get("cities") or []
            # Відсікти села/районні центри, якщо є точне місто
            prefer = [
                r for r in rows
                if re.search(rf"\b{re.escape(city_q)}\b", (r.get("name") or ""), re.I)
                and not re.search(r"\bс\.\s|селище", (r.get("name") or ""), re.I)
            ]
            pick = (prefer or rows)[0] if (prefer or rows) else None
            if pick:
                city_ref = pick.get("ref") or city_ref
                draft["city_ref"] = city_ref
                draft["city_name"] = pick.get("name") or city_q
        if city_ref and (not wh_ref) and wh_q:
            whs = await shop.np_warehouses(city_ref, wh_q)
            rows = whs.get("warehouses") or []
            if rows:
                pick = rows[0]
                wh_ref = pick.get("ref") or wh_ref
                draft["warehouse_ref"] = wh_ref
                draft["warehouse_name"] = pick.get("name") or f"відділення {wh_q}"
    except Exception:
        log.exception("np resolve from draft")
    return draft


async def _create_payment(conv_id: int, method: str = "full") -> dict:
    from . import assist, draft_ops

    history = db.list_messages(conv_id, limit=24)
    draft = draft_ops.reconcile_and_save(conv_id, history=history)
    if draft.get("out_of_range_notified") or draft.get("pause_sales"):
        return {
            "ok": False,
            "error": "Розмір поза рядом / продаж на паузі — оплату не створюємо",
            "say": "Не оформлюй оплату: розміру немає або клієнт на паузі. Передай менеджеру.",
        }
    if assist.is_bad_recipient_name(draft.get("name")):
        return {"ok": False, "error": "У чернетці немає валідного ПІБ. Попросіть ПІБ ще раз."}
    items = draft.get("items") or []
    if not items or not draft.get("phone") or not draft.get("name"):
        return {"ok": False, "error": "У чернетці потрібні товари, ПІБ і телефон. Спочатку save_draft."}
    draft = await _resolve_np_from_draft(draft)
    db.save_draft(conv_id, draft)
    if not draft.get("city_ref") or not draft.get("warehouse_ref"):
        raw = (draft.get("delivery_raw") or "").strip()
        city_q = _np_city_query_from_raw(raw, draft)
        wh_m = _NP_WH_NUM.search(raw)
        wh_q = next((g for g in wh_m.groups() if g), None) if wh_m else None
        # Клієнт уже дав «м. Херсон, відділення 24» — не крутити той самий запит
        if city_q and wh_q:
            return {
                "ok": False,
                "error": "np_refs_unresolved",
                "say": "delivery_raw_complete",
                "city_q": city_q,
                "wh_q": wh_q,
            }
        return {
            "ok": False,
            "error": "Missing required order fields",
            "say": "Уточни місто і номер відділення Нової пошти.",
        }
    fit = (draft.get("fit_size") or "").strip() or None
    site_items = []
    for it in items:
        locked, err = _lock_catalog_item(it if isinstance(it, dict) else {})
        if err or not locked:
            return {"ok": False, "error": err or "У чернетці є товар не з каталогу"}
        # Авторитетний розмір — завжди fit_size після reconcile
        if fit:
            locked["size"] = fit
        if not locked.get("size"):
            return {
                "ok": False,
                "error": f"Немає розміру для {locked.get('name') or 'товару'}",
                "say": "Спочатку підтверди розмір (зріст/вага або літера), потім оплату.",
            }
        locked["price"] = await _live_price(locked["product_id"], locked["price"])
        stock = await inventory.check_stock(locked["product_id"], locked["size"], locked["quantity"])
        if not stock.get("can_order"):
            return {
                "ok": False,
                "error": f"{locked['name']} {locked['size']} зараз не можна замовити",
                "say": "Скажи, що цього розміру немає. Оплату не створюй і не вигадуй іншу ціну.",
            }
        site_items.append(locked)
    draft["items"] = site_items
    payload = {
        "items": site_items,
        "customer": {"name": draft.get("name"), "phone": draft.get("phone")},
        "delivery": {
            "method": "nova_poshta",
            "cityRef": draft.get("city_ref"),
            "warehouseRef": draft.get("warehouse_ref"),
            "city": draft.get("city_name"),
            "warehouse": draft.get("warehouse_name"),
        },
        "payment": "cod" if method == "cod" else "full",
        "source": "meta_inbox",
        "comment": (
            f"13pm Meta Inbox conversation {conv_id}. "
            + ("Оплата: післяплата Новою поштою." if method == "cod" else "Оплата: повна онлайн.")
        ),
    }
    site = await shop.create_site_order(payload)
    payment_url = site.get("payment_url") if site.get("ok") and method != "cod" else None
    invoice_id = site.get("invoice_id") if site.get("ok") and method != "cod" else None
    pay_ref = f"inbox-{conv_id}-{int(time.time())}"
    amount = sum(int(it.get("price") or 0) * int(it.get("quantity") or 1) for it in site_items)
    if amount <= 0:
        return {"ok": False, "error": "Немає ціни в чернетці. Уточни товар через search_knowledge і збережи price."}
    mono_hook = None
    if method != "cod":
        from .mono import invoice_id_from_url, public_webhook_url

        if payment_url and not invoice_id:
            invoice_id = invoice_id_from_url(payment_url)
        # Власний інвойс з webHookUrl — щоб Mono бив у /webhook/mono
        mono_hook = public_webhook_url()
        mono = await shop.create_mono_invoice(
            amount_uah=amount,
            reference=pay_ref,
            destination="Замовлення 13pm tactic",
            items=site_items,
            web_hook_url=mono_hook,
        )
        if mono.get("ok") and mono.get("payment_url"):
            payment_url = mono["payment_url"]
            invoice_id = mono.get("invoice_id") or invoice_id
            mono_hook = mono.get("web_hook_url") or mono_hook
            if not mono_hook:
                log.warning(
                    "Mono invoice без webHookUrl conv=%s — success webhook не прийде. "
                    "Задай PUBLIC_BASE_URL=https://manager.13pm.com.ua",
                    conv_id,
                )
        elif not payment_url:
            site_err = site.get("error") or "сайт не повернув посилання"
            return {
                "ok": False,
                "error": f"Сайт: {site_err}. Mono: {mono.get('error')}",
                "site": site.get("error"),
                "mono": mono.get("error"),
            }
    if method == "cod" and not site.get("ok"):
        return {
            "ok": False,
            "error": site.get("error") or "Сайт не прийняв замовлення з післяплатою",
            "say": "Не вигадуй, що замовлення оформлене. Запропонуй обрати спосіб ще раз.",
        }
    draft["payment_method"] = method
    draft["payment_url"] = payment_url or ""
    draft["invoice_id"] = invoice_id
    draft["payment_reference"] = pay_ref if method != "cod" else draft.get("payment_reference")
    draft["amount"] = amount
    draft["mono_webhook"] = mono_hook or ""
    if site.get("ok"):
        raw = site.get("raw") if isinstance(site.get("raw"), dict) else {}
        draft["order_id"] = str(
            site.get("order_id")
            or raw.get("id")
            or raw.get("orderId")
            or draft.get("order_id")
            or ""
        )
        draft["crm_id"] = site.get("crm_id") or draft.get("crm_id")
        draft["site_order_ok"] = True
    db.save_draft(conv_id, draft)
    if not draft.get("crm_sent"):
        crm_res = await crm.add_order(draft, order_id=draft.get("order_id") or f"inbox-{conv_id}")
        draft["crm_last"] = {
            "ok": bool(crm_res.get("ok")),
            "duplicate": bool(crm_res.get("duplicate")),
            "error": (crm_res.get("error") or "")[:200],
            "status": crm_res.get("status"),
        }
        if crm_res.get("ok"):
            draft["crm_sent"] = True
            if crm_res.get("crm_id"):
                draft["crm_id"] = str(crm_res["crm_id"])
            if crm_res.get("duplicate"):
                draft["crm_duplicate"] = True
        db.save_draft(conv_id, draft)
        log.info(
            "CRM add_order conv=%s ok=%s dup=%s crm_id=%s err=%s",
            conv_id,
            crm_res.get("ok"),
            crm_res.get("duplicate"),
            crm_res.get("crm_id"),
            (crm_res.get("error") or "")[:120],
        )
    return {
        "ok": True,
        "method": method,
        "payment_url": payment_url,
        "amount": amount,
        "invoice_id": invoice_id,
        "payment_reference": draft.get("payment_reference"),
        "web_hook_url": mono_hook,
        "order_id": draft.get("order_id"),
        "crm_id": draft.get("crm_id"),
        "crm_sent": draft.get("crm_sent"),
        "say": "Клієнту вже піде одне повідомлення про оплату. Друге не пиши і кнопку сам не дублюй.",
    }


def _payment_choice(text: str) -> str | None:
    folded = (text or "").lower()
    if re.search(r"pay_cod|післяплат|накладен|наложен|при отриманн|наложк", folded):
        return "cod"
    if "pay_full" in folded or re.search(r"онлайн оплат|повн\w*\s+оплат|оплачу онлайн|карткою", folded):
        return "full"
    return None


async def _tool(name: str, args: dict, conv: dict, inbound_mid: str | None, turn: dict | None = None) -> dict:
    conv_id = conv["id"]
    try:
        blocked = guardrails.check_tool_allowed(name, args or {}, db.get_draft(conv_id))
        if blocked:
            return blocked
        if name == "react":
            try:
                applied = await meta.send_reaction(
                    conv.get("channel") or "instagram",
                    conv.get("external_id") or "",
                    inbound_mid or "",
                    args.get("reaction") or "love",
                )
            except meta.MetaError as e:
                return {"ok": False, "error": str(e)}
            db.set_reaction_by_mid(inbound_mid or "", applied)
            return {"ok": True, "reaction": applied}
        if name == "handoff_human":
            reason = (args.get("reason") or "").lower()
            blocked = any(
                word in reason
                for word in (
                    "техні", "create_payment", "invoice", "mono api",
                    "дякую", "спасибі", "вечор", "прощай", "не треба", "ні дякую",
                )
            )
            # Без широких «оплат/замовлен» — через них LLM зливав «дякую» і уточнення моделі в human
            allowed = any(
                word in reason
                for word in (
                    "менеджер", "оператор", "людин", "опт", "гурт", "співпрац", "пошит", "пошив",
                    "дроп", "поверн", "обмін", "брак", "скарг", "скарж", "конфлікт", "негатив",
                    "індивід", "немає даних", "не впевн", "посадк", "самовивіз",
                    "5xl", "6xl", "поза рядом", "більш",
                )
            )
            if blocked or not allowed:
                return {
                    "ok": False,
                    "mode": "bot",
                    "error": (
                        "Залишайся в діалозі. Не передавай людині подяки, «ні дякую», уточнення моделі "
                        "чи збій оплати. Human лише: просять менеджера, опт, скарга, брак, повернення, "
                        "самовивіз, розмір >4XL."
                    ),
                }
            sent = await _escalate(conv, (args.get("reason") or "потрібен менеджер").strip())
            if turn is not None and sent.get("ok"):
                turn["sent"] = True
            return {
                "ok": bool(sent.get("ok")),
                "mode": "human",
                "sent_to_customer": True,
                "say": "Клієнту вже відповіли від магазину. Друге повідомлення не шли.",
            }
        if name == "send_customer_message":
            body = args.get("text") or ""
            if turn and turn.get("sent"):
                return {
                    "ok": True,
                    "skipped": True,
                    "say": "Клієнту вже пішло повідомлення в цьому ході. Друге не шли.",
                }
            if re.search(r"сума до сплати|тисни кнопку|натисніть кнопку|оплата через monobank", body, re.I):
                return {
                    "ok": False,
                    "skipped": True,
                    "error": "Цей текст про оплату надсилає лише create_payment, один раз. Не дублюй його.",
                }
            result = await _send_customer_message(
                conv,
                body,
                buttons=args.get("buttons"),
                quick_replies=args.get("quick_replies"),
            )
            if result.get("ok") and turn is not None:
                turn["sent"] = True
            return result
        if name == "send_product_photos":
            ids = []
            for raw in args.get("product_ids") or []:
                try:
                    ids.append(int(raw))
                except (TypeError, ValueError):
                    continue
            per = min(max(int(args.get("per_product") or 1), 1), 2)
            sent = []
            errors = []
            labels = []
            for pid in ids[:5]:
                product = db.get_catalog_product(pid)
                if not product:
                    errors.append(f"{pid}: немає в каталозі")
                    continue
                urls = (await _product_image_urls(product))[:per]
                if not urls:
                    errors.append(f"{product.get('name')}: немає фото в каталозі")
                    continue
                name = (product.get("name") or "Товар").strip()
                price = product.get("price")
                try:
                    price_i = int(price) if price is not None else None
                except (TypeError, ValueError):
                    price_i = None
                caption = f"{name} — {price_i} грн" if price_i else name
                try:
                    await _send_customer_message(conv, caption)
                    labels.append(caption)
                except Exception as e:
                    log.warning("photo caption fail %s: %s", name, e)
                for url in urls:
                    if len(sent) >= 6:
                        break
                    try:
                        mid = await _send_photo(conv, url, name)
                        sent.append({"product_id": pid, "name": name, "price": price_i, "mid": mid, "caption": caption})
                    except Exception as e:
                        log.warning("photo fail %s: %s", name, e)
                        errors.append(f"{name}: {e}")
            if sent:
                return {
                    "ok": True,
                    "sent": sent,
                    "labels": labels,
                    "errors": errors,
                    "say": (
                        "Фото пішли з підписом назви/ціни перед кожним товаром. "
                        "Додай 1–2 речення різниці між моделями і запитай, яка цікавить. "
                        "Не пиши голослівно «скинув фото»."
                    ),
                }
            return {
                "ok": False,
                "sent": [],
                "errors": errors or ["Не вдалось надіслати жодного фото"],
                "say": "Фото НЕ надіслались. Не кажи клієнту що скинув фото. Опиши товар текстом.",
            }
        if name == "resolve_products":
            return inventory.resolve_products(args.get("query") or "", 6)
        if name == "find_products_by_size":
            return inventory.find_products_by_size(
                args.get("size") or "",
                args.get("query"),
                12,
            )
        if name == "lookup_size_chart":
            from . import size_charts
            q = (args.get("query") or "").strip()
            size = (args.get("size") or "").strip() or None
            if not size:
                size = (db.get_draft(conv_id).get("fit_size") or None)
            chart = size_charts.find_chart(q)
            if not chart:
                return {
                    "ok": False,
                    "error": "Сітки для цієї моделі в базі немає",
                    "say": "Скажи, що сітки саме для цієї назви немає, або уточни модель (WOLFHART / Zulu / Olive / Charlie / Alpha Softshell / штани).",
                    "available": [c.get("model") for c in size_charts.list_charts()],
                }
            text = size_charts.format_chart_for_client(chart, size)
            return {
                "ok": True,
                "model": chart.get("model"),
                "size": size,
                "chart_id": chart.get("id"),
                "text": text,
                "say": "Відповідай майже дослівно полем text. Не вигадуй інші см.",
            }
        if name == "suggest_size":
            height = args.get("height_cm")
            weight = args.get("weight_kg")
            ua = args.get("ua_size")
            raw = (args.get("text") or "").strip()
            # Явна літера / описка в тексті («56 (xxl)», «2xxl») важливіша за UA-таблицю
            if raw:
                from_text = sizing.suggest_from_text(raw)
                letter = inventory.extract_size_preference(raw) or inventory.extract_size(raw)
                if letter and from_text.get("size_source") == "customer":
                    _remember_fit(conv_id, size=letter, source="customer")
                    draft_now = db.get_draft(conv_id)
                    has_item = bool(draft_now.get("items"))
                    return {
                        "ok": True,
                        "size": letter,
                        "alt": None,
                        "confidence": "high",
                        "reason": from_text.get("reason") or f"клієнт вказав {letter}",
                        "out_of_range": False,
                        "say": style.size_ok(letter, with_product=has_item),
                        "next": (
                            f"Розмір {letter} — явний вибір клієнта (описки вже нормалізовано). "
                            "Не підміняй UA-таблицею. check_stock, далі оформлення."
                        ),
                        "parsed": from_text.get("parsed"),
                    }
            if raw and (height is None or weight is None or ua is None):
                parsed = sizing.parse_measurements(raw)
                height = height if height is not None else parsed.get("height_cm")
                weight = weight if weight is not None else parsed.get("weight_kg")
                ua = ua if ua is not None else parsed.get("ua_size")
            try:
                height_i = int(height) if height is not None else None
            except (TypeError, ValueError):
                height_i = None
            try:
                weight_i = int(weight) if weight is not None else None
            except (TypeError, ValueError):
                weight_i = None
            try:
                ua_i = int(ua) if ua is not None else None
            except (TypeError, ValueError):
                ua_i = None
            result = sizing.recommend(height_i, weight_i, ua_i)
            if result.get("size"):
                _remember_fit(
                    conv_id,
                    size=result.get("size"),
                    height_cm=result.get("height_cm") or height_i,
                    weight_kg=result.get("weight_kg") or weight_i,
                    alt=result.get("alt"),
                )
                draft_now = db.get_draft(conv_id)
                has_item = bool(draft_now.get("items"))
                result["say"] = style.size_ok(result["size"], with_product=has_item)
                result["next"] = (
                    f"Розмір {result['size']} збережено в чернетці — більше не питай зріст/вагу. "
                    "Якщо моделі ще немає — запитай що шукають. Якщо товар уже обраний — check_stock "
                    "і пропонуй оформлення (ПІБ, телефон, місто, відділення)."
                )
            if result.get("out_of_range"):
                result["next"] = "Можна запропонувати handoff_human, якщо клієнт хоче чекати 5–6XL."
            return result
        if name in ("search_knowledge", "search_catalog"):
            return knowledge.lookup(args.get("query") or "")
        if name == "product_details":
            from . import size_charts
            pid = int(args["product_id"])
            local = db.get_catalog_product(pid) or {}
            view = {k: v for k, v in local.items() if k != "images"}
            view["photos"] = len(local.get("images") or [])
            view["sizes_in_stock"] = inventory.enrich_product_card(local)["sizes_in_stock"] if local else []
            view["cite"] = "Називай лише ці поля. Не додавай щільність, підклад і заміри, якщо їх тут немає."
            chart = size_charts.find_chart(local.get("name") or "")
            if chart:
                view["size_chart"] = {
                    "id": chart.get("id"),
                    "model": chart.get("model"),
                    "preview": size_charts.format_chart_for_client(
                        chart, (db.get_draft(conv_id).get("fit_size") or None)
                    ),
                }
            remote = await shop.product_details(pid)
            if isinstance(remote, dict) and remote.get("ok"):
                prod = remote.get("product") if isinstance(remote.get("product"), dict) else {}
                site_price = prod.get("price")
                remote = {
                    "ok": True,
                    "name": prod.get("name"),
                    "price": site_price,
                    "short_description": (prod.get("short_description") or "")[:400],
                }
                if site_price is not None:
                    view["price"] = site_price
                    view["price_source"] = "site"
            return {"local": view, "remote": remote, "say": "Якщо remote.price є — називай його, не стару ціну з пам'яті."}
        if name == "check_stock":
            raw_size = args.get("size")
            ns = inventory.normalize_size(raw_size) if raw_size else None
            return await inventory.check_stock(
                int(args["product_id"]),
                ns or raw_size,
                int(args.get("quantity") or 1),
            )
        if name == "lookup_order":
            return await shop.lookup_order(args.get("phone"), args.get("order"))
        if name == "np_cities":
            return await shop.np_cities(args.get("query") or "")
        if name == "np_warehouses":
            return await shop.np_warehouses(args.get("city_ref") or "", args.get("query"))
        if name == "save_draft":
            return await _save_draft(conv_id, args)
        if name == "create_payment":
            if not args.get("confirm"):
                return {"ok": False, "error": "Потрібне підтвердження клієнта"}
            choice = _payment_choice((turn or {}).get("user_text") or "")
            if choice is None:
                return {
                    "ok": False,
                    "need_choice": True,
                    "error": "Клієнт ще не обрав спосіб. Запитай одним повідомленням з кнопками «Онлайн оплата» PAY_FULL і «Післяплата» PAY_COD.",
                }
            if turn and turn.get("sent"):
                return {
                    "ok": True,
                    "skipped": True,
                    "say": "Повідомлення клієнту вже пішло. Не надсилай оплату вдруге.",
                }
            draft_now = db.get_draft(conv_id)
            if draft_now.get("payment_notified") == choice:
                return {
                    "ok": True,
                    "already": True,
                    "method": choice,
                    "say": "Цей спосіб оплати вже надіслано. Не повторюй ні текст, ні кнопку.",
                }
            result = await _create_payment(conv_id, choice)
            if not result.get("ok"):
                return result
            amount = result.get("amount") or 0
            if choice == "cod":
                sent = await _send_customer_message(
                    conv,
                    f"Добре, тоді післяплата. На Новій пошті буде {amount} грн, "
                    "комісія перевізника за переказ — 2% + 20 грн. Щойно відправимо, надішлю номер ТТН.",
                )
            elif result.get("payment_url"):
                sent = await _send_customer_message(
                    conv,
                    f"Супер, {amount} грн. Ось повна оплата онлайн — кнопка відкриє Monobank.",
                    buttons=[{"type": "web_url", "title": "Оплатити 💳", "url": result["payment_url"]}],
                )
            else:
                return {"ok": False, "error": "Не вийшло створити посилання на оплату"}
            result["sent_to_customer"] = bool(sent.get("ok"))
            result["send"] = sent
            if sent.get("ok"):
                draft_now = db.get_draft(conv_id)
                draft_now["payment_notified"] = choice
                db.save_draft(conv_id, draft_now)
                if turn is not None:
                    turn["sent"] = True
            return result
        if name == "create_ttn":
            if not args.get("confirm"):
                return {"ok": False, "error": "Клієнт ще не підтвердив відправку"}
            draft = db.get_draft(conv_id)
            if draft.get("ttn"):
                return {"ok": True, "ttn": draft["ttn"], "already": True}
            result = await nova.create_ttn(draft)
            if result.get("ok"):
                draft["ttn"] = result.get("ttn")
                draft["ttn_notified"] = True
                draft["order_thanks_sent"] = True
                db.save_draft(conv_id, draft)
            return result
        return {"ok": False, "error": f"невідомий інструмент {name}"}
    except Exception as e:
        log.exception("tool %s", name)
        return {"ok": False, "error": str(e)}


def _money(text: str) -> set[int]:
    return {int(match) for match in _PRICE_RE.findall(text or "")}


def _percents(text: str) -> set[str]:
    return {match.replace(",", ".") for match in _PCT_RE.findall(text or "")}


async def _prefetch(text: str) -> str:
    """Свіжі картки і наявність до генерації, щоб модель не дописувала цифри з пам'яті."""
    size = inventory.extract_size_preference(text) or inventory.extract_size(text)
    fit = sizing.suggest_from_text(text)
    color_toks = inventory._color_tokens(text or "")
    try:
        pack = knowledge.lookup(text)
    except Exception:
        log.exception("prefetch lookup")
        pack = {}
    products = pack.get("products") or []
    asks_list = bool(size and re.search(r"які|наявн|в розмір|є розмір", text or "", re.I))
    asks_price = bool(re.search(r"цін|скільки\s+кошт|скільки\s+варт|грн", text or "", re.I))
    asks_photo = bool(re.search(r"\bфото\b|покажи|вигляд", text or "", re.I))
    asks_compare = bool(re.search(r"різниц|чим\s+відріз|порівня|що\s+краще", text or "", re.I))
    asks_color = bool(color_toks)
    if (
        not products
        and not asks_list
        and not fit.get("ok")
        and not (asks_price or asks_photo or asks_compare or asks_color or size)
    ):
        return ""
    lines = [
        "Перевірені факти цього повідомлення. Називай лише ці цифри.",
        "Не змішуй ціну і тканину різних моделей. Таблиці в сантиметрах немає — не вигадуй її.",
    ]
    if size:
        lines.append(
            f"Клієнт назвав розмір (після нормалізації описок): {size}. "
            "Це його вибір — не підміняй UA-таблицею."
        )
    if color_toks:
        color_ua = {"black": "чорний", "olive": "олива", "blue": "синій", "grey": "сірий"}
        want = ", ".join(color_ua.get(c, c) for c in sorted(color_toks))
        lines.append(
            f"Клієнт просить колір: {want}. Шукай/перевіряй саме цей колір тієї ж моделі; "
            "не навʼязуй інший з чернетки."
        )
    if fit.get("ok") and (fit.get("size") or fit.get("out_of_range")):
        parsed = fit.get("parsed") or {}
        bits = []
        if parsed.get("height_cm"):
            bits.append(f"{parsed['height_cm']} см")
        if parsed.get("weight_kg"):
            bits.append(f"{parsed['weight_kg']} кг")
        if parsed.get("ua_size"):
            bits.append(f"UA {parsed['ua_size']}")
        if fit.get("size_source") == "customer":
            lines.append(
                f"Явна літера клієнта: {fit['size']}"
                + (f" (поруч {', '.join(bits)})" if bits else "")
                + " — бери її, не таблицю UA."
            )
        elif bits:
            lines.append("Підбір розміру (логіка менеджерів 13pm): " + ", ".join(bits))
        if fit.get("size") and fit.get("size_source") != "customer":
            lines.append(f"Рекомендований розмір: {fit['size']}" + (f", альтернатива {fit['alt']}" if fit.get("alt") else ""))
            lines.append("Перед обіцянкою наявності перевір цю літеру check_stock або find_products_by_size.")
        elif fit.get("size"):
            lines.append("Перед обіцянкою наявності — check_stock на цю літеру.")
        if fit.get("out_of_range"):
            lines.append(fit.get("say") or "Розмір поза рядом 4XL — не обіцяй наявність.")
        if not products and not asks_list and not asks_color:
            return "\n".join(lines)
    if asks_list:
        found = inventory.find_products_by_size(size, text, 8)
        rows = found.get("products") or []
        if not rows:
            lines.append(f"У розмірі {size} за цим запитом товарів немає. Не кажи, що він є.")
        else:
            lines.append(f"Лише ці товари є в розмірі {size}:")
            for row in rows:
                lines.append(
                    f"- {row['name']} (id {row['product_id']}): {row['price']} грн, "
                    f"{row['available_units']} шт"
                )
        return "\n".join(lines)
    for product in products[:3]:
        facts = product.get("facts") or {}
        bits = [f"{product.get('name')} (id {product.get('product_id')}): {product.get('price')} грн"]
        if product.get("old_price"):
            bits.append(f"стара ціна {product['old_price']} грн")
        if facts.get("fabric"):
            bits.append("тканина: " + str(facts["fabric"]))
        if facts.get("colors"):
            bits.append("кольори: " + ", ".join(facts["colors"]))
        sizes = product.get("sizes_in_stock") or []
        bits.append("розміри в каталозі: " + (", ".join(sizes) if sizes else "немає"))
        lines.append("- " + "; ".join(bits))
    if size and products:
        try:
            stock = await inventory.check_stock(int(products[0]["product_id"]), size, 1)
        except Exception:
            log.exception("prefetch stock")
            stock = {}
        if stock:
            lines.append(
                f"Свіжа перевірка {stock.get('name')} розмір {stock.get('size')}: "
                f"can_order={stock.get('can_order')}, доступно {stock.get('available_units')}, "
                f"джерело {stock.get('source')}."
            )
            if not stock.get("can_order"):
                lines.append("Цього розміру зараз немає. Не кажи, що він є.")
            if stock.get("verified") is False:
                lines.append("Сайт не підтвердив залишок. Не гарантуй наявність.")
    return "\n".join(lines)


async def _scrub(client, text: str, allowed_prices: set[int], allowed_pct: set[str], photos_sent: bool, model: str) -> str:
    if not text:
        return text
    if not photos_sent:
        text = _PHOTO_LIE.sub("", text).strip()
    unknown_price = [int(n) for n in _PRICE_RE.findall(text) if int(n) not in allowed_prices]
    unknown_pct = [raw for raw in _PCT_RE.findall(text) if raw.replace(",", ".") not in allowed_pct]
    if unknown_price or unknown_pct:
        try:
            resp = await client.chat.completions.create(
                model=model,
                **_completion_kwargs(model, max_tokens=220, temperature=0),
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Виправ відповідь консультанта 13pm. Прибери суми в грн і відсотки, яких немає в дозволених. "
                            "Не додавай нових цифр, моделей і характеристик. Українською, звертайся «ваш/вам», 1–3 речення. "
                            "Якщо ціну довелося прибрати — напиши, що назвете її з картки товару, без вигаданого числа."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Дозволені суми грн: {sorted(allowed_prices)}\n"
                            f"Дозволені відсотки: {sorted(allowed_pct)}\n\n{text}"
                        ),
                    },
                ],
            )
            rewritten = _plain(resp.choices[0].message.content or "")
            if rewritten:
                text = rewritten
        except Exception:
            log.exception("scrub rewrite")

    def price_repl(match: re.Match) -> str:
        return match.group(0) if int(match.group(1)) in allowed_prices else "уточнимо ціну"

    def pct_repl(match: re.Match) -> str:
        return match.group(0) if match.group(1).replace(",", ".") in allowed_pct else ""

    text = _PRICE_RE.sub(price_repl, text)
    text = _PCT_RE.sub(pct_repl, text)
    return _plain(text)


async def _escalate(
    conv: dict,
    reason: str,
    customer_msg: str | None = None,
    *,
    keep_bot: bool = False,
) -> dict:
    """Пише клієнту, потім ставить чат у чергу. Інакше mode=human глушить саме це повідомлення.

    keep_bot=True — для OOR/waitlist: needs_human у черзі, але mode лишається bot,
    щоб «буду чекати» / повторні питання про розмір не глушились.
    """
    body = (customer_msg or "").strip() or handoff.customer_text()
    sent = await _send_customer_message(conv, body)
    if keep_bot:
        with db.conn() as c:
            c.execute(
                "UPDATE conversations SET needs_human=1, handoff_reason=? WHERE id=?",
                ((reason or "потрібен менеджер")[:200], conv["id"]),
            )
    else:
        db.mark_needs_human(conv["id"], reason)
    if _notify:
        _notify(
            conv["id"],
            type="handoff",
            needs_human=True,
            reason=reason,
            title=conv.get("username") or conv.get("name") or "Клієнт",
            preview=f"Потрібен менеджер: {reason}",
            channel=conv.get("channel"),
        )
    return sent


_COLOR_PREF_RE = re.compile(
    r"(?:колір|цвет)\s*[:=]?\s*(олива|olive|чорн\w*|black|син\w*|blue|хакі|khaki)|"
    r"\b(олива|olive)\b|"
    r"потріб\w*\s+(?:колір\s+)?(олива|olive|чорн\w*|black)|"
    r"(?:^|[!\s?.,])(чорн\w*|black|син\w*)(?:\s*[!?.]*)?(?:\s|$)|"
    r"можна\s+(чорн\w*|олива|olive|black)|"
    r"а\s+можна\s+(чорн\w*|олива|olive)|"
    r"очіку\w*\s+на\s+(чорн\w*|олива|olive|син\w*)",
    re.I,
)


def _normalize_color_label(raw: str) -> str:
    color = (raw or "").strip()
    color = re.sub(r"чорн\w*", "чорний", color, flags=re.I)
    color = re.sub(r"син\w*", "синій", color, flags=re.I)
    color = re.sub(r"\bolive\b", "олива", color, flags=re.I)
    color = re.sub(r"\bblack\b", "чорний", color, flags=re.I)
    return color


def _detect_color_pref(text: str | None) -> str | None:
    m = _COLOR_PREF_RE.search(text or "")
    if not m:
        return None
    raw = next((g for g in m.groups() if g), None)
    return _normalize_color_label(raw) if raw else None


def _maybe_switch_color_sku(draft: dict | None, text: str) -> dict:
    """Якщо клієнт просить інший колір — перемкнути interest на відповідний SKU."""
    from . import draft_ops

    d = dict(draft or {})
    color = _detect_color_pref(text)
    if not color:
        return d
    if not (d.get("interest_product_id") or d.get("items")):
        d["color_pref"] = color
        return d
    d["color_pref"] = color
    base_name = d.get("interest_product_name") or ""
    if not base_name and d.get("items") and isinstance(d["items"][0], dict):
        base_name = d["items"][0].get("name") or ""
    low = base_name.lower()
    if "zulu" in low or "зулу" in low:
        model = "ZULU"
    elif "charlie" in low or "чарлі" in low:
        model = "CHARLIE"
    elif "softshell" in low or "софтшел" in low:
        if "alpha" in low or "альф" in low:
            model = "ALPHA Softshell"
        elif "bravo" in low or "браво" in low:
            model = "BRAVO Softshell"
        else:
            model = "SOFTSHELL"
    elif "alpha" in low or "альф" in low:
        model = "ALPHA"
    elif "wolf" in low:
        model = "WOLFHART"
    else:
        model = (base_name.split("—")[0] if base_name else "").strip() or "кофта"
    q = f"{model} {color}"
    found = inventory.resolve_products(q, limit=8)
    rows = found.get("products") or []
    if rows and not re.search(r"без\s+капюш", text or "", re.I):
        filtered = [r for r in rows if not re.search(r"без\s+капюш", r.get("name") or "", re.I)]
        if filtered:
            rows = filtered
    if not rows:
        return d
    pick = inventory.pick_best_product(q, rows) or rows[0]
    # Не стрибати на іншу модель (ZULU → CHARLIE), лише колір
    pick_name = (pick.get("name") or "").lower()
    if model == "ZULU" and "zulu" not in pick_name and "зулу" not in pick_name:
        return d
    # Колір не має зривати лінійку: ALPHA Softshell + «олива» ≠ звичайні ALPHA
    if not inventory.same_sku_line(base_name, pick.get("name") or ""):
        return d
    return draft_ops.apply_product_pick(d, pick, size=d.get("fit_size"))


def _remember_fit(
    conv_id: int,
    *,
    size: str | None,
    height_cm: int | None = None,
    weight_kg: int | None = None,
    alt: str | None = None,
    source: str = "measured",
) -> dict:
    from . import draft_ops

    draft = db.get_draft(conv_id)
    # Явний вибір клієнта не перебиваємо замірами
    if size:
        if source == "measured" and draft.get("size_source") == "customer" and draft.get("fit_size"):
            size = draft.get("fit_size")
        else:
            draft["fit_size"] = inventory.normalize_size(size) or size
            draft["size_source"] = source
    if alt:
        draft["fit_alt"] = alt
    if height_cm:
        draft["height_cm"] = int(height_cm)
    if weight_kg:
        draft["weight_kg"] = int(weight_kg)
    draft = draft_ops.sync_item_sizes(draft)
    draft = draft_ops.ensure_items_from_interest(draft)
    return db.save_draft(conv_id, draft)


def _recent_user_texts(history: list[dict], text: str, limit: int = 4) -> list[str]:
    recent = [
        (m.get("text") or "").strip()
        for m in history[-(limit * 2) :]
        if m.get("direction") == "in" and (m.get("text") or "").strip()
    ]
    if not recent or recent[-1] != (text or "").strip():
        recent.append((text or "").strip())
    return [t for t in recent if t][-limit:]


def _wants_size_help(text: str) -> bool:
    from . import automation

    t = (text or "").lower()
    if automation.is_size_icebreaker(t):
        return True
    return bool(
        "size_help" in t
        or "підібрати мій розмір" in t
        or re.search(r"допомо(жи|жіть).{0,24}розмір|як підібрати розмір|підкаж(іть|и).{0,20}розмір", t)
    )


async def _nudge_waiting_measures(conv: dict) -> None:
    """Мʼякий пінг замірів; максимум 1 раз підряд — інакше зациклення на кожному inbound."""
    history = db.list_messages(conv["id"], limit=10)
    recent_nudge = 0
    for m in history[-8:]:
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "").lower()
        # Будь-яке недавнє прохання замірів / product_seen / вкладення — уже досить
        if (
            "кидайте два числа" in body
            or "зріст і вагу" in body
            or ("зріст" in body and "ваг" in body)
            or "бачу вкладення" in body
            or body.startswith("бачу ")
            or body.startswith("добре, ")
        ):
            recent_nudge += 1
    if recent_nudge >= 1:
        # Уже просили — не спамити; максимум один мʼякий повтор
        draft = db.get_draft(conv["id"])
        if draft.get("measures_nudge_hard"):
            return
        draft["measures_nudge_hard"] = True
        db.save_draft(conv["id"], draft)
        await _send_customer_message(
            conv,
            style.line("waiting_measures"),
            allow_duplicate_cta=True,
        )
        return
    await _send_customer_message(
        conv, style.line("waiting_measures_nudge"), allow_duplicate_cta=True
    )


def _exchange_howto_text(size: str | None) -> str:
    if size:
        return (
            style.PHRASES.get("exchange_howto")
            or "Зрозуміло, обмін на {size} 👌 Напишіть прізвище і телефон з замовлення — далі підкажемо тут."
        ).format(size=size)
    return (
        style.PHRASES.get("exchange_howto_nosize")
        or "Зрозуміло, зробимо обмін 👌 Напишіть потрібний розмір і прізвище/телефон з замовлення."
    )


async def _handle_size_exchange(conv: dict, text: str, draft: dict) -> dict | None:
    """Обмін розміру: чіткі кроки, без sales-ПІБ і без LLM «внутрішніх правил»."""
    from . import retail as _retail

    t = (text or "").strip()
    if not t:
        return None
    howto = _retail.is_exchange_howto_ask(t)
    exchange = _retail.is_size_exchange(t) or bool(draft.get("exchange_pending"))
    opener = _retail.is_post_order_opener(t)
    if not exchange and not opener and not (howto and draft.get("exchange_pending")):
        return None

    # Чисті заміри / літера під уже відкритий обмін — size-path нижче
    if draft.get("exchange_pending") and sizing.parse_measurements(t).get("complete"):
        return None
    if draft.get("exchange_pending") and inventory.extract_size_preference(t) and not howto:
        return None

    if opener and not exchange and not draft.get("exchange_pending") and not howto:
        await _send_customer_message(
            conv,
            style.PHRASES.get("post_order_clarify")
            or "Так, бачу 👌 Що саме потрібно по замовленню — обмін розміру, статус чи щось інше?",
            allow_duplicate_cta=True,
        )
        return {"handled": True}

    if not exchange and not (howto and draft.get("exchange_pending")):
        return None

    draft["exchange_pending"] = True
    target = _retail.exchange_target_size(t)
    received = _retail.received_size_letter(t)
    direction = _retail.exchange_size_direction(t)

    # «Прислали L, потрібен більший» → XL, потім howto після підтвердження
    if not target and received and direction == "up":
        target = sizing.next_size_up(received)
        if target:
            draft["fit_size"] = target
            draft["size_source"] = "exchange_bump"
            draft["exchange_from_size"] = received
            draft["meta_asked_size"] = True
            draft["exchange_asked"] = True
            db.save_draft(conv["id"], draft)
            body = (
                style.PHRASES.get("exchange_bump_ask")
                or "Зрозуміло, {from_size} малий 👌 Під обмін — {to_size}. Напишіть «так» або іншу літеру."
            ).format(from_size=received, to_size=target)
            await _send_customer_message(conv, body, allow_duplicate_cta=True)
            return {"handled": True}
    if not target and received and direction == "down":
        target = sizing.next_size_down(received)
        if target:
            draft["fit_size"] = target
            draft["size_source"] = "exchange_bump"
            draft["exchange_from_size"] = received
            draft["meta_asked_size"] = True
            draft["exchange_asked"] = True
            db.save_draft(conv["id"], draft)
            body = (
                style.PHRASES.get("exchange_bump_down")
                or "Зрозуміло, {from_size} великий 👌 Під обмін — {to_size}. Напишіть «так» або іншу літеру."
            ).format(from_size=received, to_size=target)
            await _send_customer_message(conv, body, allow_duplicate_cta=True)
            return {"handled": True}

    # «Так» після bump / howto / «обмен на М» / розмір уже в чернетці після stock
    confirm = bool(re.search(r"^(так|да|ок|ok|добре|хорошо|підтвердж\w*)\b", t, re.I))
    if not target and (
        howto
        or confirm
        or _retail.exchange_target_size(t)
        or (exchange and draft.get("fit_size") and draft.get("stock_ok"))
        or draft.get("exchange_escalated")
    ):
        target = target or draft.get("fit_size")

    if target:
        return await _finish_exchange_with_size(conv, target, draft)

    # Уже пояснювали кроки — лише повторити, не sales і не handoff_off
    if draft.get("exchange_escalated") or howto:
        db.save_draft(conv["id"], draft)
        await _send_customer_message(
            conv,
            _exchange_howto_text(draft.get("fit_size")),
            allow_duplicate_cta=True,
        )
        return {"handled": True}

    draft["exchange_asked"] = True
    draft["meta_asked_size"] = True
    db.save_draft(conv["id"], draft)
    await _send_customer_message(
        conv,
        style.PHRASES.get("exchange_ask_size")
        or "Зрозуміло, зробимо обмін 👌 Напишіть літеру розміру або зріст і вагу.",
        allow_duplicate_cta=True,
    )
    return {"handled": True}


async def _finish_exchange_with_size(conv: dict, size: str, draft: dict) -> dict:
    """Фіксуємо розмір обміну і чітко кажемо клієнту, що зробити далі."""
    draft = dict(draft or {})
    size = inventory.normalize_size(size) or size
    draft["fit_size"] = size
    draft["exchange_pending"] = True
    draft["meta_asked_size"] = True
    items = draft.get("items") or []
    if items and isinstance(items[0], dict):
        items[0]["size"] = size
        draft["items"] = items
    body = _exchange_howto_text(size)
    # Уже ескалювали — не слати «поза графіком», лише повторити кроки
    if draft.get("exchange_escalated"):
        db.save_draft(conv["id"], draft)
        await _send_customer_message(conv, body, allow_duplicate_cta=True)
        return {"handled": True}
    draft["exchange_escalated"] = True
    db.save_draft(conv["id"], draft)
    await _escalate(
        conv,
        f"обмін розміру → {size}",
        body,
        keep_bot=True,
    )
    return {"handled": True}


async def _handle_exchange_contacts(conv: dict, text: str, draft: dict) -> dict | None:
    """Після howto клієнт кидає прізвище/телефон з замовлення — не оформлювати як нове замовлення."""
    from . import assist as _assist

    if not draft.get("exchange_pending"):
        return None
    if not _assist.looks_like_order_details(text) and not _assist.extract_phone(text or ""):
        return None
    phone = _assist.extract_phone(text or "")
    name = _assist.extract_recipient_name(text or "")
    if phone:
        draft["phone"] = phone
        draft["exchange_order_phone"] = phone
    if name and not _assist.is_bad_recipient_name(name):
        draft["name"] = name
        draft["exchange_order_name"] = name
    draft["exchange_contacts_received"] = True
    size = draft.get("fit_size") or "ваш"
    db.save_draft(conv["id"], draft)
    body = (
        style.PHRASES.get("exchange_contacts_ack")
        or "Дякую, дані прийняли 👌 Обмін уже в роботі — відповімо тут."
    ).format(size=size)
    if not draft.get("exchange_escalated"):
        draft["exchange_escalated"] = True
        db.save_draft(conv["id"], draft)
        await _escalate(conv, f"обмін розміру → {size} (є контакти)", body, keep_bot=True)
    else:
        await _send_customer_message(conv, body, allow_duplicate_cta=True)
    return {"handled": True}


_PRODUCT_MENTION = re.compile(
    r"браво|alpha|альф\w*|delta|дельт\w*|куртк|штани|штан|кофт|худі|hoodie|"
    r"wolfhart|вольфхарт|wolf|зулу|zulu|charlie|"
    r"softshell|софтшел|поло|жилет|кітель|cat_pants|cat_jacket|cat_hoodie|cat_other",
    re.I,
)
_VAGUE_INTEREST = re.compile(
    r"хочу\s+замовити|замовити\s+зі\s+знижк|цікавить|що\s+порекоменд|які\s+є\s*\?|"
    r"що\s+є\s+в\s+наявност|оформити|бер(у|емо)|куплю|^замовити$|давайте\s+замов|"
    r"на\s+яку\s+модель|яку\s+модель|яка\s+модель|які\s+модел",
    re.I,
)
_POLITE_CLOSE = re.compile(
    r"дякую|спасибі|спасибо|благодар|хорошо|ладно|"
    r"гарного\s+(вечор|дня|ранку|тихого)|тихого\s+вечор|"
    r"на\s+все\s+добре|всього\s+добр|все\s+(маєш|добре|ок|супер)|"
    r"не\s+треба|не\s+потрібн|ні,\s*дякую|ні\s+дякую",
    re.I,
)
_SHOW_OPTIONS = re.compile(
    r"^(?:так|да|ок|ok)?\s*[,.]?\s*покаж\w*\s*[!?.]*$"
    r"|покаж\w*\s+(?:варіант|комплект|ще)",
    re.I,
)
_MEASURE_ONLY = re.compile(
    r"^(?:зріст|ваг\w*|розмір)?\s*[:=]?\s*\d{2,3}(?:\s*[/,]\s*|\s+)\d{2,3}\s*(?:кг|см)?$"
    r"|^(?:ua|уа)?\s*\d{2}\s*$"
    r"|^\d{2,3}\s*(?:см)?\s*[/,]\s*\d{2,3}\s*(?:кг)?$",
    re.I,
)


_PASSIVE_INBOUND = re.compile(
    r"^(?:"
    r"\[вкладення\]|клієнт надіслав фото(?:/пост|/вкладення)?|"
    r".{0,80}\nклієнт надіслав фото(?:/пост|/вкладення)?|"
    r"❤️|♥️|👍|🙏|👌|😂|🔥|\.+|"
    r"бачу вкладення.*"
    r")\s*$",
    re.I | re.S,
)


def _is_passive_inbound(text: str | None) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if _PASSIVE_INBOUND.match(t):
        return True
    if len(t) <= 4 and not re.search(r"\d|[a-zа-яіїєґ]", t, re.I):
        return True
    return False


def _is_polite_close(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 140:
        return False
    if re.search(r"менеджер|оператор|позов|потрібен\s+менедж|скарл|брак|поверн", t, re.I):
        return False
    if not _POLITE_CLOSE.search(t):
        return False
    # не плутати з «дякую, хочу замовити куртку»
    if _PRODUCT_MENTION.search(t) or _VAGUE_INTEREST.search(t):
        return False
    if sizing.parse_measurements(t).get("complete"):
        return False
    return True


def _needs_product_clarify(text: str, draft: dict, recent_user: list[str]) -> bool:
    """True, якщо клієнт хоче купити/дивитись, але модель ще не названа."""
    if draft.get("items") or draft.get("interest_product_id"):
        return False
    blob = "\n".join([*(recent_user or []), text or ""])
    # Картка WOLFHART / «куртка» у цьому або попередньому повідомленні — не питай штани/худі
    if _PRODUCT_MENTION.search(blob):
        return False
    if _VAGUE_INTEREST.search(text or ""):
        return True
    # Після підбору розміру «так» / коротке підтвердження без моделі
    if draft.get("fit_size") and re.search(r"^(так|да|ок|ok|беру|давай|хочу)\b", (text or "").strip(), re.I):
        return True
    return False


_CATEGORY_ONLY = re.compile(
    r"^(?:так[,.]?\s*)?(?:беру\s+|замовляю\s+|хочу\s+)?"
    r"(?:штани|куртк\w*|худі|кофт\w*|інше)\s*[!?.]*$",
    re.I,
)
_MODEL_TOKEN = re.compile(
    r"bravo|браво|alpha|альф\w*|delta|дельта|wolfhart|вольфхарт|\bwolf\b|"
    r"зулу|zulu|charlie|softshell|софтшел|зимов\w*\s+куртк",
    re.I,
)


async def _try_product_from_context(
    conv: dict,
    inbound: str,
    draft: dict,
    *,
    context: str | None = None,
) -> dict | None:
    """Якщо в тексті/share є модель — фіксуємо інтерес; items лише після розміру+stock."""
    if draft.get("items"):
        return None
    inbound = (inbound or "").strip()
    from . import retail as _retail
    # Обмін / «заказывала костюм» / лише колір — не sales-nudge замірів
    if (
        draft.get("exchange_pending")
        or _retail.is_size_exchange(inbound)
        or _retail.is_post_order_opener(inbound)
        or re.search(r"(?:колір|цвет|олива|olive)\b", inbound, re.I)
    ):
        return None
    if _retail.classify_intent(inbound) == "compare":
        return None
    # «Куртку» / CAT_* без назви моделі — не резолвити в Softshell поверх WOLFHART
    if _CATEGORY_ONLY.match(inbound) or (
        draft.get("interest_product_id") and not _MODEL_TOKEN.search(inbound)
    ):
        return None
    ctx = (context or inbound).strip()
    parsed_in = sizing.parse_measurements(inbound)
    blob = ctx if _PRODUCT_MENTION.search(ctx) else inbound
    if not _PRODUCT_MENTION.search(blob) and not _PRODUCT_MENTION.search(inbound):
        # Заміри без моделі — хай відпрацює size-path нижче
        if parsed_in.get("complete"):
            return None
        return None
    # Контекст з історії може містити «куртка» — для resolve беріть inbound, якщо там є модель
    resolve_blob = inbound if _MODEL_TOKEN.search(inbound) else blob
    if not _MODEL_TOKEN.search(resolve_blob) and _CATEGORY_ONLY.match(inbound):
        return None
    # Ярлик «Зимова куртка» / «Альфа софтшел» — іменована лінійка, не перший хіт каталогу
    from . import draft_ops as _draft_ops_prod
    named = _draft_ops_prod._resolve_named_from_text(resolve_blob)
    found = inventory.resolve_products(resolve_blob, limit=5)
    rows = found.get("products") or []
    if not rows and not named:
        return None
    # Alpha ≠ Softshell-куртка / Alpha Softshell; колір з реклами (olive ≠ чорна)
    top = named or inventory.pick_best_product(resolve_blob, rows) or (rows[0] if rows else None)
    if not top:
        return None
    # Не зривати вже відому лінійку слабшим ярликом без моделі
    cur_name = draft.get("interest_product_name") or ""
    if cur_name and inventory.sku_line(cur_name) and inventory.sku_line(top.get("name") or ""):
        if not inventory.same_sku_line(cur_name, top.get("name") or ""):
            if _draft_ops_prod.product_score(top.get("name") or "") < _draft_ops_prod.product_score(cur_name):
                top = {
                    "product_id": draft.get("interest_product_id"),
                    "name": cur_name,
                    "price": (db.get_catalog_product(int(draft["interest_product_id"])) or {}).get("price")
                    if draft.get("interest_product_id") else None,
                }
    size = draft.get("fit_size")
    draft["interest_product_id"] = top.get("product_id")
    draft["interest_product_name"] = top.get("name")
    name = top.get("name") or "модель"
    price = top.get("price")
    price_bit = f" — {price} грн" if price else ""

    # Літера в повідомленні («чи є M?») — одразу наявність, без зріст/вага
    if not size:
        size_guess = inventory.extract_size(inbound)
        if size_guess and not re.search(r"трафик|трафік|копия|group", inbound, re.I):
            size = size_guess

    async def _apply_fit_and_stock(fit: dict) -> dict | None:
        if fit.get("out_of_range"):
            already_oor = bool(draft.get("out_of_range_notified"))
            draft["out_of_range_notified"] = True
            draft["pause_sales"] = True
            draft["stock_ok"] = False
            draft.pop("fit_size", None)
            db.save_draft(conv["id"], draft)
            body = (
                style.PHRASES.get("out_of_range_again")
                if already_oor
                else (
                    fit.get("say")
                    or style.PHRASES.get("size_too_big")
                    or "Зараз максимум 4XL — для ваших параметрів може бути малий."
                )
            )
            await _send_customer_message(conv, body, allow_duplicate_cta=True)
            return {"handled": True}
        if fit.get("ok") and fit.get("size"):
            sz = fit["size"]
            draft["fit_size"] = sz
            draft["size_source"] = "measured"
            draft["items"] = [{
                "product_id": top["product_id"],
                "name": top.get("name"),
                "price": top.get("price"),
                "quantity": 1,
                "size": sz,
            }]
            db.save_draft(conv["id"], draft)
            await _reply_size_availability(conv, sz, draft, allow_cross_sell=False)
            return {"handled": True}
        return None

    # Заміри в цьому ж повідомленні з моделлю — одразу розмір, без другого «напишіть зріст»
    if parsed_in.get("complete"):
        fit = sizing.suggest_from_text(inbound)
        handled = await _apply_fit_and_stock(fit)
        if handled:
            return handled

    # Розмір уже є — тоді items + check_stock
    if size and not draft.get("out_of_range_notified"):
        items = [{
            "product_id": top["product_id"],
            "name": top.get("name"),
            "price": top.get("price"),
            "quantity": 1,
            "size": size,
        }]
        draft["items"] = items
        draft["fit_size"] = size
        db.save_draft(conv["id"], draft)
        await _reply_size_availability(conv, size, draft, allow_cross_sell=False)
        return {"handled": True}

    # Заміри вже є в чернетці — одразу наявність, не питай зріст/вагу вдруге
    if draft.get("height_cm") or draft.get("weight_kg") or draft.get("ua_size"):
        if draft.get("height_cm") and draft.get("weight_kg"):
            fit = sizing.suggest_from_text(
                f"{draft.get('height_cm')} {draft.get('weight_kg')}"
            )
        elif draft.get("ua_size"):
            fit = sizing.recommend(ua_size=int(draft["ua_size"]))
        else:
            fit = {}
        handled = await _apply_fit_and_stock(fit)
        if handled:
            return handled

    db.save_draft(conv["id"], draft)
    from . import automation as _auto
    # Менеджер уже в чаті після inbound — не перебиваємо
    if _auto.page_or_manager_replied_after_inbound(db.list_messages(conv["id"], limit=16)):
        return {"handled": True}
    # Meta/бот уже просили зріст — лише коротко зафіксувати модель, без другого size-ask
    if not _auto.should_ask_measurements(conv["id"], draft):
        quiet = style.line("product_seen_quiet", name=name, price=price_bit)
        await _send_customer_message(conv, quiet, allow_duplicate_cta=True)
        return {"handled": True}
    await _send_customer_message(conv, _product_seen_line(name, top, inbound))
    return {"handled": True}


def _product_seen_line(name: str, product: dict, inbound: str) -> str:
    """Живе відкриття по товару: знижка / «хочу замовити» / звичайне."""
    from . import retail as _retail

    price = product.get("price")
    old = product.get("old_price")
    price_bit = f" — {price} грн" if price else ""
    t = (inbound or "").lower()
    wants_discount = bool(re.search(r"знижк|скидк|акці|дешев", t, re.I))
    wants_order = bool(
        _retail.classify_intent(inbound) == "order_start"
        or re.search(r"замов|бер(у|емо)|куплю|оформ", t, re.I)
    )
    if wants_discount and price:
        old_bit = f" замість {old}" if old and int(old) > int(price) else ""
        return style.line(
            "product_seen_discount", name=name, price=price, old=old_bit
        )
    if wants_order:
        return style.line("product_seen_order", name=name, price=price_bit)
    return style.line("product_seen", name=name, price=price_bit)


def _bot_asked_measurements(history: list[dict]) -> bool:
    for m in history[-6:]:
        if m.get("direction") != "out":
            continue
        body = (m.get("text") or "").lower()
        if "зріст" in body and "ваг" in body:
            return True
    return False


_CAT_QUERY = {
    "CAT_PANTS": "штани",
    "CAT_JACKET": "куртка",
    "CAT_HOODIE": "худі",
    "CAT_OTHER": "",
}
_PAY_BTNS = [
    {"type": "postback", "title": "Онлайн оплата", "payload": "PAY_FULL"},
    {"type": "postback", "title": "Післяплата", "payload": "PAY_COD"},
]


async def _offer_payment_choice(conv: dict, *, after_confirm: bool = False) -> dict:
    """Після «Так» / ORDER_CONFIRM — завжди ведемо на оплату, без тиші."""
    body = style.PHRASES.get("pay_choose") or "Оберіть спосіб оплати 👌"
    if after_confirm:
        body = "Замовлення підтвердили ✅\n" + body
    await _send_customer_message(
        conv,
        body,
        buttons=_PAY_BTNS,
        allow_duplicate_cta=True,
    )
    return {"handled": True}
_PAY_PROBLEM = re.compile(
    r"оплата\s+не\s+прошл|не\s+можу\s+оплат|двічі\s+списал|гроші\s+списал|"
    r"рахунок\s+не\s+відкри|оплат\w+\s+не\s+працю|посилання\s+не\s+відкри",
    re.I,
)


def _recent_stock_reply(conv_id: int, size: str) -> bool:
    """Чи бот щойно вже підтвердив наявність цього розміру (не дублювати)."""
    size_l = (size or "").strip().lower()
    if not size_l:
        return False
    for m in reversed(db.list_messages(conv_id, limit=10)):
        if m.get("direction") != "out" or m.get("sender") != "bot":
            continue
        body = (m.get("text") or "").lower()
        if "наявност" in body and size_l in body.split():
            return True
        return False
    return False


async def _reply_size_availability(
    conv: dict,
    size: str,
    draft: dict,
    *,
    allow_cross_sell: bool = False,
) -> None:
    """Не обіцяємо наявність без check_stock, якщо товар уже в чернетці."""
    from . import retail

    if _recent_stock_reply(conv["id"], size):
        await _send_customer_message(
            conv,
            f"Так, {size} ми вже перевірили — є в наявності 👌 "
            "Якщо оформлюємо — напишіть «замовляю».",
            allow_duplicate_cta=True,
        )
        return

    items = draft.get("items") or []
    if not items:
        await _send_customer_message(
            conv,
            style.size_ok(size, with_product=False),
            quick_replies=style.PRODUCT_QUICK,
        )
        return
    first = items[0] if isinstance(items[0], dict) else {}
    pid = first.get("product_id")
    if not pid:
        await _send_customer_message(conv, style.PHRASES["size_unverified"].format(size=size))
        return
    try:
        stock = await inventory.check_stock(int(pid), size, 1)
    except Exception:
        log.exception("size stock check")
        stock = {}
    if stock.get("can_order"):
        draft["stock_ok"] = True
        if isinstance(items[0], dict):
            items[0]["size"] = size
            draft["items"] = items
        db.save_draft(conv["id"], draft)
        # «Підійде S?» — спочатку підтвердження, не сухий sales CTA
        hist = db.list_messages(conv["id"], limit=4)
        last_in = ""
        for m in reversed(hist):
            if m.get("direction") == "in" and (m.get("text") or "").strip():
                last_in = m.get("text") or ""
                break
        if re.search(r"підійд|подойд|чи\s+сяде|сяде\s*\?", last_in, re.I):
            body = style.line("size_ok_confirm", size=size)
        else:
            body = style.size_ok(size, with_product=True)
        if allow_cross_sell:
            nudge = retail.cross_sell_nudge(draft)
            if nudge:
                body = f"{body}\n\nДо речі: {nudge}"
                draft = retail.mark_cross_sell_offered(draft)
                db.save_draft(conv["id"], draft)
        await _send_customer_message(conv, body)
    elif stock.get("ok") is False or stock.get("can_order") is False:
        draft["stock_ok"] = False
        db.save_draft(conv["id"], draft)
        # альтернативи в тій же категорії
        name = first.get("name") or ""
        kind = retail.garment_kind(name)
        q = {"pants": "штани", "jacket": "куртка", "hoodie": "худі"}.get(kind or "", "")
        alt_lines = ""
        if q:
            try:
                cached = inventory.find_products_by_size(size, q, limit=4).get("products") or []
                alts = await inventory.verify_products_in_size(cached, size, limit=2)
                alts = [a for a in alts if a.get("product_id") != pid]
                if alts:
                    alt_lines = "\nМожу запропонувати схоже в цьому розмірі:\n" + "\n".join(
                        f"• {a.get('name')} — {a.get('price')} грн" for a in alts
                    )
            except Exception:
                log.exception("size missing alts")
        named = (first.get("name") or "цій моделі").strip()
        missing = f"Розмір {size} на {named} зараз немає. Можу підказати схожу модель або напишемо, коли зʼявиться."
        await _send_customer_message(
            conv,
            (missing + alt_lines).strip(),
            quick_replies=style.PRODUCT_QUICK if not alt_lines else None,
        )
    else:
        await _send_customer_message(conv, style.PHRASES["size_unverified"].format(size=size))


async def _send_complement_options(conv: dict, draft: dict) -> None:
    """«Так покажіть» після крос-сейлу — список іншого типу, без оформлення поточної позиції."""
    from . import retail

    items = draft.get("items") or []
    first = items[0] if items and isinstance(items[0], dict) else {}
    name = first.get("name") or draft.get("interest_product_name") or ""
    size = draft.get("fit_size") or first.get("size")
    q = retail.complementary_query(name)
    kind = retail.garment_kind(name)
    if not q:
        await _send_customer_message(
            conv,
            "Можу показати штани, куртку чи худі — що додати?",
            quick_replies=style.PRODUCT_QUICK,
        )
        return
    rows = inventory.complementary_products(name, size, limit=6)
    filtered = []
    for row in rows:
        if row.get("product_id") and row.get("product_id") == first.get("product_id"):
            continue
        if kind and retail.garment_kind(row.get("name") or "") == kind:
            continue
        filtered.append(row)
    if size and filtered:
        try:
            filtered = await inventory.verify_products_in_size(filtered, size, limit=2)
        except Exception:
            log.exception("complement stock")
            filtered = filtered[:2]
    else:
        filtered = filtered[:2]
    if not filtered:
        await _send_customer_message(
            conv,
            f"Під розмір {size or 'ваш'} зараз немає окремого комплекту. "
            "Можемо лишити поточну модель або глянути іншу категорію.",
            quick_replies=style.PRODUCT_QUICK,
        )
        return
    lines = "\n".join(f"• {r.get('name')} — {r.get('price')} грн" for r in filtered)
    draft["shown_products"] = [
        {
            "product_id": r.get("product_id"),
            "name": r.get("name"),
            "price": r.get("price"),
            "size": size,
        }
        for r in filtered
    ]
    draft["cross_sell_offered"] = True
    db.save_draft(conv["id"], draft)
    label = {"куртка": "куртки", "штани": "штани", "худі": "худі"}.get(q, q)
    size_bit = f" (розмір {size})" if size else ""
    await _send_customer_message(
        conv,
        f"До комплекту{size_bit} є {label}:\n{lines}\n"
        "Напишіть назву, якщо додаємо, або «ні» — лишаємо як є.",
    )


async def _handle_payload_shortcuts(conv: dict, text: str, draft: dict, known_size: str | None) -> dict | None:
    """Швидкі гілки для кнопок Meta без LLM."""
    raw = (text or "").strip()
    up = raw.upper()

    # Категорія одягу
    for payload, query in _CAT_QUERY.items():
        if payload not in up:
            continue
        from . import draft_ops
        draft = draft_ops.sync_draft_product(conv["id"], db.list_messages(conv["id"], limit=20))
        # Уже є конкретна модель (BRAVO тощо) і йде оформлення — не стрибати на ALPHA
        if draft.get("interest_product_id") and (
            draft_ops.order_in_progress(draft)
            or (
                (payload == "CAT_PANTS" and re.search(r"штан", (draft.get("interest_product_name") or ""), re.I))
                or (payload == "CAT_JACKET" and re.search(r"куртк|softshell|wolf", (draft.get("interest_product_name") or ""), re.I))
                or (payload == "CAT_HOODIE" and re.search(r"худі|кофт|zulu|зулу|charlie", (draft.get("interest_product_name") or ""), re.I))
                or payload == "CAT_OTHER"
            )
        ):
            draft = draft_ops.ensure_items_from_interest(draft)
            db.save_draft(conv["id"], draft)
            size = known_size or draft.get("fit_size")
            pname = draft.get("interest_product_name") or "модель"
            if draft.get("phone") and draft.get("delivery_raw") and size:
                await _send_customer_message(
                    conv,
                    f"Беремо {pname}, розмір {size}👌 "
                    "Дані доставки вже є — оберіть оплату нижче або напишіть, що змінити.",
                    buttons=_PAY_BTNS,
                )
                return {"handled": True}
            if size:
                await _reply_size_availability(conv, size, draft, allow_cross_sell=False)
                return {"handled": True}
            await _send_customer_message(
                conv,
                f"Оформлюємо {pname}👌 Напишіть зріст і вагу — перевірю розмір.",
            )
            return {"handled": True}
        draft["interest_category"] = payload
        db.save_draft(conv["id"], draft)
        if payload == "CAT_OTHER":
            await _send_customer_message(
                conv,
                "Підкажіть назву або що саме шукаєте — підберу варіанти 👌",
            )
            return {"handled": True}
        size = known_size or draft.get("fit_size")
        if size:
            found = inventory.find_products_by_size(size, query, limit=6)
            cached = found.get("products") or []
            rows = await inventory.verify_products_in_size(cached, size, limit=3)
            if not rows:
                await _send_customer_message(
                    conv,
                    f"У розмірі {size} зараз немає підтверджених варіантів у «{query}». "
                    "Можу перевірити інший розмір або іншу категорію.",
                    quick_replies=style.PRODUCT_QUICK,
                )
                return {"handled": True}
            lines = []
            for row in rows:
                mark = "✅" if row.get("verified") else "•"
                lines.append(f"{mark} {row.get('name')} — {row.get('price')} грн")
            body = (style.PHRASES.get("stock_verified_list") or (
                "У розмірі {size} зараз підтверджено:\n{lines}\n"
                "Який беремо? Напишіть назву — перевірю ще раз і оформлю 👌"
            )).format(size=size, lines="\n".join(lines))
            draft["shown_products"] = [
                {
                    "product_id": r["product_id"],
                    "name": r.get("name"),
                    "price": r.get("price"),
                    "size": size,
                    "verified": bool(r.get("verified")),
                }
                for r in rows
            ]
            db.save_draft(conv["id"], draft)
            await _send_customer_message(conv, body)
            return {"handled": True}
        from . import automation as _auto_cat
        if _auto_cat.should_ask_measurements(conv["id"], draft):
            await _send_customer_message(conv, style.line("size_ask_fast"))
        return {"handled": True}

    # Розмір кнопкою
    size_hit = re.search(r"\bSIZE_(XS|S|M|L|XL|XXL|2XL|3XL|4XL)\b", up)
    if size_hit:
        size = inventory.normalize_size(size_hit.group(1))
        if size:
            _remember_fit(conv["id"], size=size, source="customer")
            draft = db.get_draft(conv["id"])
            await _reply_size_availability(conv, size, draft)
            return {"handled": True}

    # Підтвердження замовлення — ніколи не мовчати після «Так»
    if "ORDER_CONFIRM_YES" in up:
        draft_c = db.get_draft(conv["id"])
        if draft_c.get("out_of_range_notified") or draft_c.get("pause_sales") or draft_c.get("stock_ok") is False:
            await _send_customer_message(
                conv,
                "За вашими параметрами цей розмір зараз не оформлюємо. "
                "Напишемо вам, коли зʼявиться більший.",
            )
            return {"handled": True}
        from . import draft_ops
        hist = db.list_messages(conv["id"], limit=24)
        draft_c = draft_ops.reconcile_and_save(conv["id"], history=hist)
        draft_c["order_confirmed"] = True
        db.save_draft(conv["id"], draft_c)
        if draft_c.get("payment_notified"):
            await _send_customer_message(
                conv,
                "Оплату вже оформили ✅ Щойно відправимо — надішлемо ТТН сюди 📦",
            )
            return {"handled": True}
        return await _offer_payment_choice(conv, after_confirm=True)
    if "ORDER_CONFIRM_EDIT" in up:
        draft_e = db.get_draft(conv["id"])
        draft_e["order_confirmed"] = False
        db.save_draft(conv["id"], draft_e)
        await _send_customer_message(
            conv,
            style.PHRASES.get("order_confirm_edit")
            or "Добре, що саме змінити — товар, розмір, ПІБ, телефон чи відділення НП?",
        )
        return {"handled": True}

    # Текстом «онлайн» / «післяплата» — те саме, що кнопки
    if re.search(r"(онлайн|монобанк|картк\w*\s+оплат|повн\w*\s+оплат)", raw, re.I) and (
        draft.get("order_confirmed") or draft.get("items")
    ):
        up = "PAY_FULL"
    elif re.search(r"(післяплат\w*|накладен\w*|при\s+отриманн\w*|налож\w*)", raw, re.I) and (
        draft.get("order_confirmed") or draft.get("items")
    ):
        up = "PAY_COD"

    # Оплата
    if "PAY_FULL" in up or "PAY_COD" in up:
        method = "cod" if "PAY_COD" in up else "full"
        draft_pay = db.get_draft(conv["id"])
        if draft_pay.get("payment_notified") == method:
            await _send_customer_message(
                conv,
                "Цей спосіб уже оформлено ✅ Якщо треба інший — напишіть.",
            )
            return {"handled": True}
        result = await _create_payment(conv["id"], method=method)
        if result.get("ok"):
            amount = result.get("amount") or 0
            if method == "cod":
                await _send_customer_message(
                    conv,
                    f"Добре, тоді післяплата. На Новій пошті буде {amount} грн, "
                    "комісія перевізника за переказ — 2% + 20 грн. Щойно відправимо — надішлю ТТН 📦",
                    allow_duplicate_cta=True,
                )
            else:
                url = result.get("payment_url") or ""
                hook = result.get("web_hook_url") or ""
                if not url:
                    await _send_customer_message(
                        conv,
                        "Не вийшло створити посилання на оплату. Спробуйте післяплату або ще раз онлайн 👌",
                        buttons=_PAY_BTNS,
                        allow_duplicate_cta=True,
                    )
                    return {"handled": True}
                body = (
                    f"Супер, {amount} грн. Ось повна оплата онлайн — кнопка відкриє Monobank."
                    + ("" if hook else "")
                )
                await _send_customer_message(
                    conv,
                    body,
                    buttons=[{"type": "web_url", "title": "Оплатити 💳", "url": url}],
                    allow_duplicate_cta=True,
                )
            draft_pay = db.get_draft(conv["id"])
            draft_pay["payment_notified"] = method
            db.save_draft(conv["id"], draft_pay)
            return {"handled": True}
        err = result.get("error") or "Не вийшло створити оплату"
        err_l = err.lower()
        # Дружелюбніше, без сирого traceback / англ. API у чат
        if result.get("say") == "delivery_raw_complete" or err == "np_refs_unresolved":
            city_q = result.get("city_q") or ""
            wh_q = result.get("wh_q") or ""
            draft_pay = db.get_draft(conv["id"])
            draft_pay["needs_np_manual"] = True
            draft_pay["np_pending_city"] = city_q
            draft_pay["np_pending_warehouse"] = wh_q
            db.save_draft(conv["id"], draft_pay)
            dest = f"{city_q}, відділення {wh_q}".strip(", ")
            msg = (
                f"Дякуємо, відділення вже є ({dest}) ✅ "
                "Зараз звіримо його в Новій пошті і підтвердимо відправку сюди — "
                "якщо щось не зійдеться, менеджер напише."
            )
            await _send_customer_message(conv, msg, allow_duplicate_cta=True)
            # У чергу менеджеру без другого повідомлення клієнту
            with db.conn() as c:
                c.execute(
                    "UPDATE conversations SET needs_human=1, handoff_reason=? WHERE id=?",
                    (
                        f"НП refs не з резолвились: {dest}. Перевірити відділення вручну.",
                        conv["id"],
                    ),
                )
            if _notify:
                _notify(conv["id"], type="handoff", needs_human=True)
            return {"handled": True}
        if "ПІБ" in err or "телефон" in err or "товар" in err_l or "чернетц" in err_l:
            msg = (
                "Щоб оформити оплату, потрібні товар, ПІБ і телефон. "
                "Напишіть їх одним повідомленням — і знову оберіть спосіб 👌"
            )
        elif "missing" in err_l or "required" in err_l or "field" in err_l:
            msg = (
                "Щоб завершити оформлення, уточніть місто і номер відділення Нової пошти "
                "(наприклад: Львів, відділення 68) — і знову оберіть оплату 👌"
            )
        else:
            msg = "Не вийшло оформити оплату зараз 👌 Оберіть спосіб ще раз або напишіть місто/відділення."
        await _send_customer_message(conv, msg, buttons=_PAY_BTNS, allow_duplicate_cta=True)
        return {"handled": True}

    return None


async def reply(conv: dict, text: str, history: list[dict], inbound_mid: str | None = None) -> str | None:
    from . import assist, automation, humanize, retail

    # Менеджер уже відповів — повна тиша (навіть якщо mode ще bot через race)
    if (db.get_conversation(conv["id"]) or {}).get("mode") == "human":
        if automation.page_or_manager_replied_after_inbound(history):
            return {"handled": True}
    if automation.page_or_manager_replied_after_inbound(history):
        return {"handled": True}

    # Порожній текст (часто «тихе» вкладення вже оброблене) — не слати пусті відповіді
    if not (text or "").strip():
        return {"handled": True}

    draft_early = automation.sync_ask_flags_from_history(conv["id"], history)
    if automation.history_said_out_of_range(history):
        if not draft_early.get("out_of_range_notified"):
            draft_early["out_of_range_notified"] = True
            draft_early["pause_sales"] = True
            db.save_draft(conv["id"], draft_early)
    # Образа / 🖕 — не глотати як «пасивний стікер» до situation-гілки
    if humanize.inbound_situation(text) == "hostile":
        pass  # обробить блок situation нижче
    elif _is_passive_inbound(text) and (
        draft_early.get("out_of_range_notified")
        or draft_early.get("pause_sales")
        or automation.recently_asked_measurements(history)
        or automation.manager_has_last_word(history)
    ):
        return {"handled": True}
    # Образа / «не пишіть» — повна тиша (уже відповіли один раз)
    if draft_early.get("do_not_contact") or draft_early.get("hostile_muted"):
        return {"handled": True}
    # Кнопки підтвердження / оплати — одразу, до інших гілок (інакше «Так» губиться)
    up_early = (text or "").upper()
    pay_text = bool(
        draft_early.get("order_confirmed")
        and re.search(
            r"(онлайн|монобанк|післяплат\w*|накладен\w*|при\s+отриманн\w*|налож\w*|повн\w*\s+оплат)",
            text or "",
            re.I,
        )
    )
    if pay_text or any(p in up_early for p in ("ORDER_CONFIRM_YES", "ORDER_CONFIRM_EDIT", "PAY_FULL", "PAY_COD")):
        early_pay = await _handle_payload_shortcuts(conv, text, draft_early, None)
        if early_pay:
            return early_pay
    # Спочатку сенс ходу від моделі: описки й контекст, не нові списки слів
    from . import understand as understand_mod
    understood = await understand_mod.understand_turn(text, history, draft_early)
    if understood.get("ok"):
        draft_early["understood_intent"] = understood.get("intent")
        if understood.get("height_cm"):
            draft_early["height_cm"] = understood["height_cm"]
        if understood.get("weight_kg"):
            draft_early["weight_kg"] = understood["weight_kg"]
        if understood.get("color"):
            draft_early["color_pref"] = understood["color"]
        db.save_draft(conv["id"], draft_early)
        if understood.get("reply_needed") is False:
            return {"handled": True}
        if understood.get("intent") == "unclear":
            await _send_customer_message(
                conv,
                "Не зовсім зрозумів повідомлення 👌 Напишіть, будь ласка, модель або зріст і вагу — підкажу.",
                quick_replies=style.PRODUCT_QUICK,
            )
            return {"handled": True}
        text = understand_mod.canonicalize_inbound(text, understood)
    if draft_early.get("pause_sales") or draft_early.get("out_of_range_notified"):
        # Кнопки підтвердження / оплати мають дійти до своїх хендлерів (там уже блок OOR)
        if any(p in up_early for p in ("ORDER_CONFIRM", "PAY_FULL", "PAY_COD")):
            pass
        else:
            sit = humanize.resolve_situation(
                text, understood=understood, history=history, draft=draft_early,
            )
            if sit == "hostile":
                pass  # обробить блок situation нижче
            elif sit in ("soft_ack", "later", "waitlist", "price_decline", "order_decline", "parcel_hold"):
                pass  # обробить блок situation нижче
            elif sit is None and not re.search(
                r"менеджер|розмір|размер|зріст|рост|ваг|вес|модель|інш|альтернатив|"
                r"обмін|обмен|поверну|присл|заказыва|замовля|"
                r"цін|цена|фото|скільки|сколько|бушлат|куртк|штан|"
                r"\b\d{2,3}\b",
                text or "",
                re.I,
            ):
                return {"handled": True}
            elif draft_early.get("exchange_pending"):
                pass  # обмін/заміри під обмін — далі по гілках
    # Підбір розміру / новий товар — не глушити шаблоном «вже відправлено»
    if automation.sale_in_progress(history, draft_early) and not draft_early.get("ttn"):
        if draft_early.get("ttn_notified") or draft_early.get("shipment_by_manager"):
            automation.clear_shipment_lock(conv["id"])
            draft_early = db.get_draft(conv["id"])
    post_ship = (
        automation.order_fulfilled(draft_early) or automation.recent_shipment_outbound(history)
    ) and not automation.sale_in_progress(history, draft_early)
    # Після реального ТТН — статус/FAQ/нове замовлення, без пушу каталогу
    if post_ship:
        reason = handoff.detect(text)
        if reason:
            await _escalate(conv, reason)
            return {"handled": True}
        # Новий інтерес («давайте з липучками») — зняти блок і продовжити продаж
        if retail.is_new_order_intent(text or "") or _PRODUCT_MENTION.search(text or ""):
            shipped = retail.post_shipment_reply(text, draft_early)
            if shipped and shipped.get("send"):
                await _send_customer_message(conv, shipped["send"], quick_replies=shipped.get("quick_replies"))
            automation.clear_shipment_lock(conv["id"])
            return {"handled": True}
        else:
            shipped = retail.post_shipment_reply(text, draft_early)
            if shipped and shipped.get("send"):
                await _send_customer_message(
                    conv,
                    shipped["send"],
                    buttons=shipped.get("buttons"),
                    quick_replies=shipped.get("quick_replies"),
                    allow_duplicate_cta=True,
                )
                if shipped.get("allow_sales"):
                    automation.clear_shipment_lock(conv["id"])
                    d = db.get_draft(conv["id"])
                    d.pop("fit_size", None)
                    d.pop("items", None)
                    db.save_draft(conv["id"], d)
                return {"handled": True}
            # Коротке «дякую/ок» після ТТН — не мовчати
            if humanize.inbound_situation(text) in ("soft_ack", "later") or humanize.is_soft_ack(text):
                await _send_customer_message(
                    conv,
                    style.PHRASES.get("shipped_ack")
                    or "Дякуємо 👌 Якщо щось по посилках — пишіть.",
                    allow_duplicate_cta=True,
                )
                return {"handled": True}
            await _send_customer_message(
                conv,
                "Ваше замовлення вже в роботі / відправлене 📦 "
                "Можу підказати по ТТН, доставці чи допомогти з новим замовленням — напишіть, що потрібно.",
                allow_duplicate_cta=True,
            )
            return {"handled": True}

    # «Не потрібно / знаю розмір» після прохання зросту-ваги — просимо літеру, не «відправлено»
    # Але 5–7XL / EU 68+ — одразу OOR, не просити S–4XL
    _skip_big = inventory.extract_size(text or "")
    if not _skip_big:
        _m_skip = re.search(r"\b([5-7])\s*(?:[xх]\s*[lл]|хі|хи)\b", text or "", re.I)
        if _m_skip:
            _skip_big = f"{_m_skip.group(1)}XL"
    if _skip_big and sizing.letter_out_of_range(_skip_big):
        draft_early["out_of_range_notified"] = True
        draft_early["pause_sales"] = True
        db.save_draft(conv["id"], draft_early)
        await _send_customer_message(
            conv,
            (style.PHRASES.get("size_letter_oor") or "Зараз максимум 4XL. Розмір {size} немає.").format(
                size=_skip_big
            ),
        )
        return {"handled": True}
    # «Знаю розмір» без літери — просимо літеру. Якщо літера вже є — нижче size_pref.
    # «Не потрібно» після відмови від замовлення — не питать літеру знову.
    if retail.is_size_skip(text) and (
        automation.recently_asked_measurements(history)
        or draft_early.get("meta_asked_size")
        or _bot_asked_measurements(history)
    ):
        already = inventory.extract_size_preference(text) or inventory.extract_size(text)
        if already and not sizing.letter_out_of_range(already):
            from . import draft_ops as _draft_ops_skip

            _remember_fit(conv["id"], size=already, source="customer")
            draft_early = _draft_ops_skip.reconcile_and_save(
                conv["id"], history=history, inbound_text=text
            )
            draft_early = _maybe_switch_color_sku(draft_early, text or "")
            db.save_draft(conv["id"], draft_early)
            if draft_early.get("interest_product_id") or (draft_early.get("items") or []):
                await _reply_size_availability(conv, already, draft_early, allow_cross_sell=False)
            else:
                await _send_customer_message(
                    conv,
                    (style.PHRASES.get("size_already_known") or "Розмір {size} прийняв 👌").format(
                        size=already
                    ),
                    quick_replies=style.PRODUCT_QUICK,
                )
            return {"handled": True}
        if draft_early.get("pause_sales") or humanize.inbound_situation(text) == "order_decline":
            draft_early["pause_sales"] = True
            db.save_draft(conv["id"], draft_early)
            await _send_customer_message(conv, humanize.order_decline_reply(draft_early))
            return {"handled": True}
        if re.search(r"не\s+потрібн|не\s+треба|не\s+надо", text or "", re.I):
            # Відмова, не «знаю свій розмір»
            draft_early["pause_sales"] = True
            db.save_draft(conv["id"], draft_early)
            await _send_customer_message(conv, humanize.order_decline_reply(draft_early))
            return {"handled": True}
        await _send_customer_message(
            conv,
            style.PHRASES.get("size_letter_ask")
            or "Добре 👌 Напишіть ваш розмір літерою (S, M, L, XL, 2XL, 3XL або 4XL) — перевірю наявність.",
        )
        return {"handled": True}

    # Вибачення за посилку / «без знижки» / «+» — не продаємо розмір зі старої чернетки
    situation = humanize.resolve_situation(
        text, understood=understood, history=history, draft=draft_early,
    )
    manager_last = automation.manager_has_last_word(history)
    if situation == "hostile":
        already = bool(draft_early.get("hostile_replied") or draft_early.get("do_not_contact"))
        draft_early["pause_sales"] = True
        draft_early["do_not_contact"] = True
        draft_early["hostile_muted"] = True
        draft_early["hostile_replied"] = True
        db.save_draft(conv["id"], draft_early)
        try:
            from . import assist as _assist_hostile
            _assist_hostile.mark_followup_blocked(conv["id"], "hostile")
        except Exception:
            pass
        if already or manager_last:
            return {"handled": True}
        await _send_customer_message(conv, humanize.hostile_reply())
        return {"handled": True}
    if situation == "parcel_hold":
        draft_early["pause_sales"] = True
        db.save_draft(conv["id"], draft_early)
        if manager_last:
            return {"handled": True}
        await _send_customer_message(conv, humanize.parcel_hold_reply())
        return {"handled": True}
    if situation == "order_decline":
        draft_early["pause_sales"] = True
        db.save_draft(conv["id"], draft_early)
        if manager_last:
            return {"handled": True}
        await _send_customer_message(conv, humanize.order_decline_reply(draft_early))
        return {"handled": True}
    if situation in ("price_decline", "later", "waitlist"):
        from . import draft_ops
        draft_early = draft_ops.reconcile_and_save(
            conv["id"], draft_early, history, inbound_text=text
        )
        if situation == "price_decline" and not (
            draft_early.get("items") or draft_early.get("interest_product_id")
        ):
            pick = draft_ops.latest_inbound_named_product(history, text)
            if pick:
                draft_early = draft_ops.apply_product_pick(draft_early, pick)
        draft_early["pause_sales"] = True
        db.save_draft(conv["id"], draft_early)
        # waitlist після відповіді менеджера — все одно коротко підтвердити очікування
        if manager_last and situation != "waitlist":
            return {"handled": True}
        if situation == "waitlist":
            # колір з повідомлення («очікую на чорну»)
            cm = re.search(
                r"(?:на\s+)?(чорн\w*|олива|olive|black|син\w*|хакі)",
                text or "",
                re.I,
            )
            if cm:
                color = cm.group(1)
                color = re.sub(r"чорн\w*", "чорний", color, flags=re.I)
                color = re.sub(r"син\w*", "синій", color, flags=re.I)
                draft_early["color_pref"] = color
                db.save_draft(conv["id"], draft_early)
            body = humanize.waitlist_reply(draft_early)
        elif situation == "later":
            body = humanize.later_reply()
        else:
            body = humanize.price_decline_reply(draft_early)
        await _send_customer_message(conv, body)
        return {"handled": True}
    if situation == "soft_ack" and manager_last:
        return {"handled": True}
    if situation == "soft_ack" and (
        draft_early.get("out_of_range_notified")
        or draft_early.get("pause_sales")
        or humanize.history_closed_size_topic(history)
    ):
        return {"handled": True}
    if situation == "soft_ack" and not manager_last:
        if re.search(r"дякую|спасибі|спасибо", text or "", re.I):
            draft_early["pause_sales"] = True
            db.save_draft(conv["id"], draft_early)
            await _send_customer_message(
                conv,
                style.PHRASES.get("polite_close")
                or "Дякую вам! Якщо щось знадобиться — пишіть.",
            )
            return {"handled": True}
        last_out = ""
        for m in reversed(history or []):
            if m.get("direction") == "out" and (m.get("text") or "").strip():
                last_out = m.get("text") or ""
                break
        if re.search(r"бажаєте замовити|оформити замовлення|оформити відправк", last_out, re.I):
            items = draft_early.get("items") or []
            product = (items[0] or {}).get("name") if items and isinstance(items[0], dict) else None
            await _send_customer_message(
                conv,
                style.order_ready(product=product, size=draft_early.get("fit_size")),
            )
            return {"handled": True}

    garbled = humanize.garbled_dump_reply(text)
    if garbled:
        await _send_customer_message(conv, garbled, quick_replies=style.PRODUCT_QUICK)
        return {"handled": True}
    redirect = humanize.off_topic_redirect(text, history, draft_early)
    if redirect:
        await _send_customer_message(conv, redirect, quick_replies=style.PRODUCT_QUICK)
        return {"handled": True}
    ack = humanize.trivial_ack_reply(text, draft_early)
    if ack and retail.classify_intent(text) not in ("order_start", "size_help", "stock_ask"):
        await _send_customer_message(conv, ack)
        return {"handled": True}

    # Самовідновлення чернетки на кожному inbound (товар / розмір / контакти)
    from . import draft_ops
    draft_early = draft_ops.reconcile_and_save(
        conv["id"], draft_early, history, inbound_text=text
    )
    # Ціна / сітка — до повторного «розмір уже перевірили»
    price_ask_early = re.search(
        r"(?:яка|яку|скільки|какая|какой).{0,20}(?:цін|цен|кошту|акці)|вартіст|"
        r"(?:ціна|цена|ценам)\b|скок\w*\s*(?:цін|цен|сто\w*)|"
        r"поч[её]м|по\s*ч[её]м",
        text or "",
        re.I,
    )
    chart_ask_early = bool(
        retail.classify_intent(text) == "size_chart"
        or re.search(r"розмірн\w*\s+сітк|сітк\w*\s+розмір|таблиц\w*\s+розмір|сітку\b", text or "", re.I)
    )

    # «Коли пошиєте 64–66 / 5XL?» — OOR, не просити зріст знову
    big_q = sizing.oversized_size_question(text or "")
    if big_q and big_q.get("out_of_range"):
        draft_early["out_of_range_notified"] = True
        draft_early["pause_sales"] = True
        draft_early["out_of_range_reason"] = (big_q.get("reason") or "")[:200]
        db.save_draft(conv["id"], draft_early)
        await _send_customer_message(
            conv,
            big_q.get("say")
            or "Зараз максимум 4XL. Більші розміри поки не шиємо — напишемо, коли зʼявляться 👌",
            allow_duplicate_cta=True,
        )
        return {"handled": True}

    # Колір у тому ж повідомленні, що й розмір («Чорна !!! 2xxl») — спочатку SKU
    draft_early = _maybe_switch_color_sku(draft_early, text or "")
    if draft_early.get("color_pref"):
        db.save_draft(conv["id"], draft_early)

    # «XL думаю будет большая» / «L малий» — зсунути розмір, не підтверджувати той самий
    fit_fb = retail.size_fit_feedback(
        text or "",
        current_size=draft_early.get("fit_size"),
    )
    if not fit_fb and understood.get("ok") and understood.get("intent") in ("size_down", "size_up"):
        from_sz = understood.get("size") or draft_early.get("fit_size")
        if from_sz:
            fit_fb = retail.size_fit_feedback(
                f"{from_sz} буде {'великий' if understood['intent'] == 'size_down' else 'малий'}",
                current_size=from_sz,
            )
    if fit_fb and not retail.is_size_exchange(text or ""):
        from_sz = fit_fb.get("from_size")
        to_sz = fit_fb.get("to_size")
        if fit_fb.get("edge") or not to_sz:
            await _send_customer_message(
                conv,
                (
                    f"Зрозуміло, {from_sz} вже {'найменший' if fit_fb.get('direction') == 'down' else 'найбільший'} "
                    f"у нашому ряді 👌 Можу підказати іншу модель або записати в очікування."
                ),
            )
            return {"handled": True}
        _remember_fit(conv["id"], size=to_sz, source="customer")
        draft_early = draft_ops.reconcile_and_save(
            conv["id"], history=history, inbound_text=text
        )
        draft_early["fit_size"] = to_sz
        draft_early["size_source"] = "customer"
        draft_early["size_feedback_from"] = from_sz
        db.save_draft(conv["id"], draft_early)
        if draft_early.get("interest_product_id") or (draft_early.get("items") or []):
            feel = "великий" if fit_fb.get("direction") == "down" else "малий"
            await _send_customer_message(
                conv,
                style.line(
                    "size_feedback_shift",
                    from_size=from_sz,
                    to_size=to_sz,
                    feel=feel,
                ),
            )
            await _reply_size_availability(
                conv, to_sz, draft_early, allow_cross_sell=False
            )
            return {"handled": True}
        feel = "великий" if fit_fb.get("direction") == "down" else "малий"
        await _send_customer_message(
            conv,
            style.line(
                "size_feedback_shift_ask",
                from_size=from_sz,
                to_size=to_sz,
                feel=feel,
            ),
            quick_replies=style.PRODUCT_QUICK,
        )
        return {"handled": True}

    # «Потрібна S» — одразу наявність, до nudge «Кидайте два числа»
    size_pref_early = inventory.extract_size_preference(text or "")
    if (
        size_pref_early
        and not price_ask_early
        and not chart_ask_early
        and not retail.is_size_exchange(text or "")
        and not sizing.letter_out_of_range(size_pref_early)
    ):
        _remember_fit(conv["id"], size=size_pref_early, source="customer")
        draft_early = draft_ops.reconcile_and_save(
            conv["id"], history=history, inbound_text=text
        )
        # після reconcile знову підтягнути колір (reconcile може повернути оливу з історії)
        draft_early = _maybe_switch_color_sku(draft_early, text or "")
        db.save_draft(conv["id"], draft_early)
        if draft_early.get("interest_product_id") or (draft_early.get("items") or []):
            await _reply_size_availability(
                conv, size_pref_early, draft_early, allow_cross_sell=False
            )
            return {"handled": True}
        await _send_customer_message(
            conv,
            (
                style.PHRASES.get("size_already_known")
                or "Розмір {size} прийняв 👌 Яку модель оформлюємо?"
            ).format(size=size_pref_early),
            quick_replies=style.PRODUCT_QUICK,
        )
        return {"handled": True}

    # «Розмір 56» / «размер 54» без літери — одразу UA→літера, не LLM
    ua_alone = sizing.parse_measurements(text or "").get("ua_size")
    if (
        ua_alone
        and not inventory.extract_size_preference(text or "")
        and not re.search(r"цін|цена|скільки|фото", text or "", re.I)
        and (draft_early.get("interest_product_id") or (draft_early.get("items") or []))
        and len((text or "").strip()) < 80
    ):
        fit_ua = sizing.recommend(ua_size=int(ua_alone))
        if fit_ua.get("out_of_range"):
            draft_early["out_of_range_notified"] = True
            draft_early["pause_sales"] = True
            db.save_draft(conv["id"], draft_early)
            await _send_customer_message(conv, fit_ua.get("say") or style.PHRASES["size_too_big"])
            return {"handled": True}
        if fit_ua.get("size"):
            _remember_fit(conv["id"], size=fit_ua["size"], source="customer")
            draft_early = db.get_draft(conv["id"])
            draft_early["ua_size"] = ua_alone
            draft_early["size_source"] = "customer"
            db.save_draft(conv["id"], draft_early)
            await _reply_size_availability(
                conv, fit_ua["size"], draft_early, allow_cross_sell=False
            )
            return {"handled": True}

    # «Яка ціна» / «яка цена» / «54 розмір, ціна?» — цифра з картки; UA-розмір одразу
    price_ask = re.search(
        r"(?:яка|яку|скільки|какая|какой).{0,20}(?:цін|цен|кошту|акці)|вартіст|"
        r"(?:ціна|цена)\b|скок\w*\s*(?:цін|цен|сто\w*)",
        text or "",
        re.I,
    )
    ua_in_text = sizing.parse_measurements(text or "").get("ua_size")
    if price_ask or (ua_in_text and re.search(r"цін|цена|скільки", text or "", re.I)):
        # Порожня або слабка чернетка (кепка) — підтягнути товар з недавнього out / Meta
        if not (draft_early.get("items") or draft_early.get("interest_product_id")) or draft_ops.is_weak_interest(
            draft_ops._draft_product_label(draft_early)
        ):
            for m in list(reversed(history or []))[:12]:
                blob = m.get("text") or ""
                pick = draft_ops._resolve_from_page_echo(blob)
                if not pick:
                    pick = draft_ops._resolve_named_from_text(blob)
                if not pick and inventory.detected_model_keys(blob):
                    found = inventory.resolve_products(blob, limit=5)
                    rows = found.get("products") or []
                    if rows:
                        pick = inventory.pick_best_product(blob, rows)
                if not pick:
                    continue
                if draft_ops.should_upgrade_interest(
                    draft_ops._draft_product_label(draft_early), pick
                ):
                    draft_early = draft_ops.apply_product_pick(draft_early, pick)
                    db.save_draft(conv["id"], draft_early)
                    break
        item = (draft_early.get("items") or [{}])[0] if draft_early.get("items") else {}
        if not isinstance(item, dict):
            item = {}
        name = item.get("name") or draft_early.get("interest_product_name")
        price = item.get("price")
        interest_name = draft_early.get("interest_product_name") or ""
        # Якщо id у чернетці застарів (WOLFHART-ім'я, а id = інший SKU) — ціна з назви інтересу
        if interest_name and name and draft_ops.product_score(interest_name) > draft_ops.product_score(name):
            name = interest_name
            price = None
        if name and (
            not price
            or draft_ops.product_score(interest_name) >= 70
            or draft_ops.product_score(name) >= 70
        ):
            found = inventory.resolve_products(interest_name or name, limit=3)
            rows = found.get("products") or []
            if rows:
                pick = inventory.pick_best_product(interest_name or name, rows) or rows[0]
                if draft_ops.product_score(pick.get("name") or "") >= 70:
                    name = pick.get("name") or name
                    if pick.get("price") is not None:
                        price = pick.get("price")
                    draft_early = draft_ops.apply_product_pick(
                        draft_early, pick, size=draft_early.get("fit_size")
                    )
                    db.save_draft(conv["id"], draft_early)
        if not price and draft_early.get("interest_product_id"):
            prod = db.get_catalog_product(int(draft_early["interest_product_id"])) or {}
            name = name or prod.get("name")
            price = prod.get("price")
        if ua_in_text:
            fit_ua = sizing.recommend(ua_size=int(ua_in_text))
            if fit_ua.get("out_of_range"):
                draft_early["out_of_range_notified"] = True
                draft_early["pause_sales"] = True
                db.save_draft(conv["id"], draft_early)
                body = fit_ua.get("say") or style.PHRASES["size_too_big"]
                if name and price:
                    body = f"{name} зараз {price} грн. {body}"
                await _send_customer_message(conv, body)
                return {"handled": True}
            if fit_ua.get("size"):
                draft_early["fit_size"] = fit_ua["size"]
                draft_early["ua_size"] = ua_in_text
                draft_early["size_source"] = "customer"
                db.save_draft(conv["id"], draft_early)
        if name and price:
            fit = draft_early.get("fit_size")
            old = None
            item0 = (draft_early.get("items") or [{}])[0] if draft_early.get("items") else {}
            if isinstance(item0, dict):
                old = item0.get("old_price")
            if not old and draft_early.get("interest_product_id"):
                prod_old = db.get_catalog_product(int(draft_early["interest_product_id"])) or {}
                old = prod_old.get("old_price")
                if prod_old.get("name"):
                    name = prod_old.get("name") or name
                if prod_old.get("price") is not None:
                    price = prod_old.get("price")
            if old and int(old) > int(price):
                head = f"{name} зараз {price} грн замість {old} — це вже зі знижкою."
            else:
                head = f"{name} зараз {price} грн."
            if fit:
                tail = f" За розміром орієнтуємось на {fit}."
            elif automation.should_ask_measurements(conv["id"], draft_early):
                tail = " Якщо зручно — напишіть зріст і вагу одним рядком, підберу розмір."
            else:
                # Meta вже питала зріст — не дублювати довгим CTA
                tail = ""
            body = f"{head}{tail}".strip()
            if chart_ask_early:
                from . import size_charts
                chart = size_charts.find_chart(str(name or ""))
                if chart:
                    body = body + "\n\n" + size_charts.format_chart_for_client(
                        chart, draft_early.get("fit_size")
                    )
            await _send_customer_message(conv, body)
            return {"handled": True}

    # Розмірна сітка / обхвати — одразу таблиця, не «напишіть зріст»
    if retail.classify_intent(text) == "size_chart" or re.search(
        r"розмірн\w*\s+сітк|сітк\w*\s+розмір|таблиц\w*\s+розмір",
        text or "",
        re.I,
    ):
        from . import size_charts

        q = (
            draft_early.get("interest_product_name")
            or ((draft_early.get("items") or [{}])[0] or {}).get("name")
            or text
        )
        chart = size_charts.find_chart(str(q or ""))
        if not chart:
            # з історії inbound з моделлю
            for m in reversed(history or []):
                if m.get("direction") != "in":
                    continue
                chart = size_charts.find_chart(m.get("text") or "")
                if chart:
                    break
        if chart:
            body = size_charts.format_chart_for_client(chart, draft_early.get("fit_size"))
            await _send_customer_message(
                conv,
                body + "\n\nЯкщо зручно — напишіть зріст і вагу, підберу літеру під вас 👌",
                allow_duplicate_cta=True,
            )
            return {"handled": True}
        await _send_customer_message(
            conv,
            "Підкажіть модель (наприклад WOLFHART, Zulu, ALPHA Softshell) — надішлю сітку в см 👌",
            quick_replies=style.PRODUCT_QUICK,
        )
        return {"handled": True}

    if retail.classify_intent(text) == "photo_ask":
        pid = draft_early.get("interest_product_id")
        item0 = (draft_early.get("items") or [{}])[0] if draft_early.get("items") else {}
        if isinstance(item0, dict) and item0.get("product_id"):
            pid = item0.get("product_id")
        product = db.get_catalog_product(int(pid)) if pid else None
        urls = (await _product_image_urls(product))[:2] if product else []
        label = (product or {}).get("name") or draft_early.get("interest_product_name") or ""
        price = (product or {}).get("price")
        if urls and product:
            caption = f"{label} — {int(price)} грн" if price else label
            await _send_customer_message(conv, caption or "Ось фото моделі 👌")
            for url in urls:
                try:
                    await _send_photo(conv, url, label or "Фото")
                except Exception:
                    log.exception("photo ask send")
            return {"handled": True}
        if label:
            await _send_customer_message(
                conv,
                f"По {label} окремого фото в каталозі зараз немає. "
                "На картці товару є вигляд. Напишіть, з шевроном чи без — підкажу різницю.",
            )
            return {"handled": True}

    # Обмін: прізвище/телефон з замовлення — не оформлювати як нове замовлення з НП
    draft_ex_early = db.get_draft(conv["id"])
    if draft_ex_early.get("exchange_pending"):
        ex_contacts = await _handle_exchange_contacts(conv, text, draft_ex_early)
        if ex_contacts:
            return ex_contacts

    # Дані для відправки (ПІБ/телефон/місто/відділення) — база, і вночі теж.
    order_hit = None if draft_ex_early.get("exchange_pending") else assist.try_order_details_reply(
        conv, text, history
    )
    if order_hit and order_hit.get("send"):
        await _send_customer_message(
            conv,
            order_hit["send"],
            buttons=order_hit.get("buttons"),
            quick_replies=order_hit.get("quick_replies"),
            allow_duplicate_cta=bool(order_hit.get("buttons") or order_hit.get("kind") == "pay_already"),
        )
        return {"handled": True}
    if order_hit and order_hit.get("already"):
        return await _offer_payment_choice(conv, after_confirm=True)

    # Подяка / «ні, дякую» / «гарного вечора» — не в чергу менеджера
    _polite_parsed = sizing.parse_measurements(text or "")
    if (
        (_is_polite_close(text) or humanize.is_soft_ack(text))
        and retail.classify_intent(text) not in ("order_start", "size_help", "stock_ask", "photo_ask")
        and not _polite_parsed.get("complete")
        and not _polite_parsed.get("oversized_ua")
        and not re.search(r"розмір|наявн|цін|цена|фото|хл|\d{2,3}\s*розмір", text or "", re.I)
    ):
        # Після відправки вже оброблено вище тишею; тут — звичайне закриття
        await _send_customer_message(
            conv,
            style.PHRASES.get("polite_close")
            or "Дякую вам! Якщо щось знадобиться — пишіть, завжди на звʼязку 👋",
        )
        return {"handled": True}

    # Чисте вітання на початку діалогу
    if retail.classify_intent(text) == "greeting":
        out_count = sum(1 for m in history if m.get("direction") == "out")
        if out_count == 0:
            params = agent_params()
            await _send_customer_message(
                conv,
                style.PHRASES.get("greeting") or retail.greeting_reply(params["name"]),
                quick_replies=style.PRODUCT_QUICK,
            )
            return {"handled": True}

    # Знижка / «скоко скидка» — якщо модель уже в чернетці, відповісти ціною
    if retail.classify_intent(text) == "faq_discount":
        d_disc = db.get_draft(conv["id"])
        name = d_disc.get("interest_product_name")
        price = None
        old = None
        item0 = (d_disc.get("items") or [{}])[0] if d_disc.get("items") else {}
        if isinstance(item0, dict):
            name = name or item0.get("name")
            price = item0.get("price")
            old = item0.get("old_price")
        if not price and d_disc.get("interest_product_id"):
            prod = db.get_catalog_product(int(d_disc["interest_product_id"])) or {}
            name = name or prod.get("name")
            price = prod.get("price")
            old = prod.get("old_price")
        if name and price:
            if old and int(old) > int(price):
                body = (
                    f"{name} зараз {price} грн замість {old} — це вже зі знижкою. "
                    "Окремої додаткової знижки немає."
                )
            else:
                body = (
                    f"{name} зараз {price} грн. "
                    "Окремої додаткової знижки зараз немає — можу підібрати розмір, якщо актуально."
                )
            await _send_customer_message(conv, body)
            return {"handled": True}

    # Статус / ТТН / «коли буде» після оформлення — не FAQ і не тиша
    if re.search(
        r"ттн|накладн|де\s+(мо[єе]\s+)?(замовлен|посилк)|статус\s+замов|"
        r"відстеж|tracking|коли\s+(прийде|буде|приблизно)|скільки\s+йде",
        text or "",
        re.I,
    ):
        d_track = db.get_draft(conv["id"])
        ttn = (d_track.get("ttn") or "").strip()
        eta = "Зазвичай Нова пошта 1–2 дні між містами 📦"
        if ttn:
            body = (style.PHRASES.get("shipped_tracking") or "ТТН: {ttn}").format(ttn=ttn)
            if re.search(r"коли|скільки\s+йде|приблизно", text or "", re.I):
                body = f"{eta}\n{body}"
            await _send_customer_message(
                conv,
                body,
                buttons=[{
                    "type": "web_url",
                    "title": "Відстежити",
                    "url": f"https://novaposhta.ua/tracking/{ttn}",
                }],
                allow_duplicate_cta=True,
            )
            return {"handled": True}
        if d_track.get("payment_notified") or d_track.get("order_id") or d_track.get("order_confirmed"):
            city = d_track.get("city_name") or ""
            wh = d_track.get("warehouse_name") or d_track.get("delivery_raw") or ""
            dest = ", ".join(x for x in [city, wh] if x)[:120]
            await _send_customer_message(
                conv,
                "Замовлення вже в роботі"
                + (f" ({dest})" if dest else "")
                + f". {eta} ТТН зʼявиться щойно передамо на Нову пошту — надішлемо сюди.",
                allow_duplicate_cta=True,
            )
            return {"handled": True}

    # FAQ доставка/оплата/повернення/графік — без LLM
    faq = retail.faq_reply(text)
    if faq:
        await _send_customer_message(conv, faq)
        return {"handled": True}

    # Порівняння двох відомих моделей — з каталогу, без LLM (~25с)
    compare = retail.compare_reply(text)
    if compare:
        await _send_customer_message(conv, compare)
        return {"handled": True}

    # Сценарій «на зиму / для полювання» тощо
    use_case = retail.use_case_reply(text)
    if use_case and not _PRODUCT_MENTION.search(text or ""):
        await _send_customer_message(conv, use_case, quick_replies=style.PRODUCT_QUICK)
        return {"handled": True}

    # Збій оплати — бот пропонує повтор, не одразу менеджер
    if _PAY_PROBLEM.search(text or ""):
        await _send_customer_message(
            conv,
            style.PHRASES.get("pay_retry")
            or "Давайте ще раз спробуємо оплату 👌 Оберіть зручний спосіб нижче.",
            buttons=_PAY_BTNS,
        )
        return {"handled": True}

    reason = handoff.detect(text)
    if reason:
        await _escalate(conv, reason)
        return {"handled": True}

    # Обмін / «заказывала… розмір не той» — до product/nudge, інакше зациклить «Кидайте два числа»
    draft_ex = db.get_draft(conv["id"])
    exchange_hit = await _handle_size_exchange(conv, text, draft_ex)
    if exchange_hit:
        return exchange_hit

    # «Чорна !!!» / зміна кольору — не плутати з ярликом [olive] у рекламі
    draft_color = db.get_draft(conv["id"])
    color = _detect_color_pref(text)
    if color and (draft_color.get("interest_product_id") or draft_color.get("items")):
        interest_nm = draft_color.get("interest_product_name") or ""
        want_cols = inventory._color_tokens(text or "")
        have_cols = inventory._row_color_tokens({"name": interest_nm})
        color_is_change = bool(want_cols and not (want_cols & have_cols))
        # Ярлик реклами з тим самим кольором / перший вибір моделі — не color-ack
        ad_same_color = bool(_PRODUCT_MENTION.search(text or "")) and not color_is_change
        if ad_same_color:
            color = None  # fall through до product/size
        else:
            sz_in = inventory.extract_size_preference(text or "") or inventory.extract_size(text or "")
            fit_msg = sizing.suggest_from_text(text or "")
            if sz_in and not sizing.letter_out_of_range(sz_in):
                draft_color["fit_size"] = sz_in
                draft_color["size_source"] = "customer"
            elif fit_msg.get("ok") and fit_msg.get("size") and not fit_msg.get("out_of_range"):
                draft_color["fit_size"] = fit_msg["size"]
                draft_color["size_source"] = fit_msg.get("size_source") or "measured"
                parsed_c = fit_msg.get("parsed") or {}
                if parsed_c.get("height_cm"):
                    draft_color["height_cm"] = parsed_c["height_cm"]
                if parsed_c.get("weight_kg"):
                    draft_color["weight_kg"] = parsed_c["weight_kg"]
            if color_is_change:
                draft_color = _maybe_switch_color_sku(draft_color, text or "")
            db.save_draft(conv["id"], draft_color)
            sz = draft_color.get("fit_size")
            pid = draft_color.get("interest_product_id")
            if not pid and (draft_color.get("items") or []):
                it0 = draft_color["items"][0]
                if isinstance(it0, dict):
                    pid = it0.get("product_id")
            stock_ok = None
            if pid and sz:
                try:
                    st = await inventory.check_stock(int(pid), sz, 1)
                    stock_ok = bool(st.get("can_order"))
                except Exception:
                    stock_ok = None
            elif pid and color_is_change:
                stock_ok = True
            pname = draft_color.get("interest_product_name") or ""
            if not color_is_change and not sz:
                color = None  # нічого нового — далі звичайний шлях
            elif stock_ok is False:
                await _send_customer_message(
                    conv,
                    f"На жаль, {color}"
                    + (f" у {sz}" if sz else "")
                    + " зараз немає"
                    + (f" на «{pname}»" if pname else "")
                    + ". Можу записати в очікування або підказати інший колір 👌",
                )
                return {"handled": True}
            elif sz and stock_ok:
                draft_color["stock_ok"] = True
                db.save_draft(conv["id"], draft_color)
                await _send_customer_message(
                    conv,
                    (style.PHRASES.get("color_ack_sized") or "Так, {color} 👌 Розмір {size} є. Бажаєте оформити?").format(
                        color=color, size=sz
                    ),
                )
                return {"handled": True}
            elif color_is_change:
                await _send_customer_message(
                    conv,
                    (style.PHRASES.get("color_ack") or "Так, колір {color} є 👌 Напишіть зріст і вагу.").format(
                        color=color
                    ),
                )
                return {"handled": True}

    inbound_text = (text or "").strip()
    inbound_fit = sizing.suggest_from_text(inbound_text)
    inbound_parsed = inbound_fit.get("parsed") or {}
    recent_user = _recent_user_texts(history, inbound_text)
    # Підтягнути назву з попереднього inbound (текст + title share), якщо зараз лише «хочу замовити»
    if not _PRODUCT_MENTION.search(text or ""):
        for m in reversed(history[-8:]):
            if m.get("direction") != "in":
                continue
            att_ctx = meta.attachment_context(m.get("attachments") or [])
            blob = f"{m.get('text') or ''}\n{att_ctx}".strip()
            if _PRODUCT_MENTION.search(blob):
                text = f"{text}\n{blob}".strip() if text else blob
                break
            # Збережений текст після enrich (caption/vision) уже в m.text
            if _PRODUCT_MENTION.search(m.get("text") or ""):
                prev = (m.get("text") or "").strip()
                text = f"{text}\n{prev}".strip() if text else prev
                break
    # Свіжі заміри в цьому повідомленні важливіші за старий fit_size (наприклад S)
    if inbound_parsed.get("height_cm") and inbound_parsed.get("weight_kg"):
        parsed_now = inbound_parsed
        fit_early = inbound_fit
    else:
        parsed_now = sizing.parse_measurements(inbound_text)
        fit_early = sizing.suggest_from_text(*recent_user)
    draft_now = db.get_draft(conv["id"])

    # 5–7XL / «7хі» у тексті — одразу OOR, не просити літеру S–4XL
    big_letter = inventory.extract_size(inbound_text)
    if not big_letter:
        m_big = re.search(r"\b([5-7])\s*(?:[xх]\s*[lл]|хі|хи)\b", inbound_text, re.I)
        if m_big:
            big_letter = f"{m_big.group(1)}XL"
    if big_letter and sizing.letter_out_of_range(big_letter):
        draft_now["out_of_range_notified"] = True
        draft_now["pause_sales"] = True
        db.save_draft(conv["id"], draft_now)
        await _send_customer_message(
            conv,
            (style.PHRASES.get("size_letter_oor") or "Зараз максимум 4XL. Розмір {size} немає.").format(
                size=big_letter
            ),
        )
        return {"handled": True}

    # Лише зріст або лише вага — добрати друге число (з чернетки теж), не йти в LLM
    merged_h = parsed_now.get("height_cm") or draft_now.get("height_cm")
    merged_w = parsed_now.get("weight_kg") or draft_now.get("weight_kg")
    if (
        (parsed_now.get("height_cm") or parsed_now.get("weight_kg"))
        and not parsed_now.get("ua_size")
        and not parsed_now.get("oversized_ua")
        and not (merged_h and merged_w)
        and not re.search(r"цін|цена|фото|скільки", inbound_text, re.I)
    ):
        if parsed_now.get("height_cm"):
            draft_now["height_cm"] = int(parsed_now["height_cm"])
        if parsed_now.get("weight_kg"):
            draft_now["weight_kg"] = int(parsed_now["weight_kg"])
        db.save_draft(conv["id"], draft_now)
        if draft_now.get("height_cm") and not draft_now.get("weight_kg"):
            await _send_customer_message(
                conv,
                style.PHRASES.get("need_weight") or "Дякую 👌 Напишіть ще вагу в кг — підберу розмір.",
                allow_duplicate_cta=True,
            )
            return {"handled": True}
        if draft_now.get("weight_kg") and not draft_now.get("height_cm"):
            await _send_customer_message(
                conv,
                style.PHRASES.get("need_height") or "Дякую 👌 Напишіть ще зріст у см — підберу розмір.",
                allow_duplicate_cta=True,
            )
            return {"handled": True}

    waist_now = inbound_parsed.get("waist_cm") or (fit_early.get("parsed") or {}).get("waist_cm")
    if fit_early.get("out_of_range") and (
        inbound_parsed.get("complete")
        or inbound_parsed.get("oversized_ua")
        or (waist_now or 0) >= 120
    ):
        draft_now.pop("fit_size", None)
        draft_now.pop("fit_alt", None)
        draft_now["stock_ok"] = False
        already = bool(draft_now.get("out_of_range_notified"))
        draft_now["out_of_range_notified"] = True
        draft_now["out_of_range_reason"] = (fit_early.get("reason") or "")[:200]
        if inbound_parsed.get("height_cm"):
            draft_now["height_cm"] = inbound_parsed["height_cm"]
        if inbound_parsed.get("weight_kg"):
            draft_now["weight_kg"] = inbound_parsed["weight_kg"]
        if waist_now:
            draft_now["waist_cm"] = waist_now
        if inbound_parsed.get("ua_size"):
            draft_now["ua_size"] = inbound_parsed["ua_size"]
        db.save_draft(conv["id"], draft_now)
        if already:
            await _send_customer_message(
                conv,
                style.PHRASES.get("out_of_range_again")
                or "Так, поки максимум 4XL. Можу ще підказати по моделях до 4XL 👌",
                allow_duplicate_cta=True,
            )
            return {"handled": True}
        draft_now["pause_sales"] = True
        db.save_draft(conv["id"], draft_now)
        await _escalate(
            conv,
            fit_early.get("reason") or "розмір поза рядом / потрібен менеджер",
            fit_early.get("say") or style.PHRASES["size_too_big"],
            keep_bot=True,
        )
        return {"handled": True}
    # Явна літера клієнта в чернетці важливіша за UA зі старої історії («56→3XL»)
    known_size = None
    if draft_now.get("size_source") == "customer" and draft_now.get("fit_size"):
        known_size = draft_now.get("fit_size")
    elif fit_early.get("ok") and not fit_early.get("out_of_range") and fit_early.get("size"):
        # свіжий текст з літерою (size_source=customer) — ок; UA з історії — ні
        if fit_early.get("size_source") == "customer" or inbound_parsed.get("complete"):
            # complete заміри в цьому inbound — можна; UA-only з recent_user без inbound — ні
            if inbound_parsed.get("height_cm") and inbound_parsed.get("weight_kg"):
                known_size = fit_early.get("size")
            elif inbound_parsed.get("ua_size") and not draft_now.get("fit_size"):
                known_size = fit_early.get("size")
            elif fit_early.get("size_source") == "customer":
                known_size = fit_early.get("size")
    if not known_size and not fit_early.get("out_of_range"):
        known_size = draft_now.get("fit_size")

    # Клієнт явно обрав літеру («Я думаю L») — перебиває XL зі зросту/ваги
    size_pref = inventory.extract_size_preference(inbound_text)
    if size_pref and not retail.is_size_exchange(inbound_text):
        _remember_fit(conv["id"], size=size_pref, source="customer")
        draft_now = draft_ops.reconcile_and_save(
            conv["id"], history=history, inbound_text=inbound_text
        )
        items = draft_now.get("items") or []
        if not items and draft_now.get("interest_product_id"):
            prod = db.get_catalog_product(int(draft_now["interest_product_id"])) or {}
            draft_now["items"] = [{
                "product_id": draft_now["interest_product_id"],
                "name": draft_now.get("interest_product_name") or prod.get("name"),
                "price": prod.get("price"),
                "quantity": 1,
                "size": size_pref,
            }]
        elif items and isinstance(items[0], dict):
            items[0]["size"] = size_pref
            draft_now["items"] = items
        draft_now["fit_size"] = size_pref
        db.save_draft(conv["id"], draft_now)
        known_size = size_pref
        if draft_now.get("exchange_pending"):
            return await _finish_exchange_with_size(conv, size_pref, draft_now)
        from . import assist as _assist_sz
        has_contact = bool(
            draft_now.get("phone")
            and draft_now.get("name")
            and not _assist_sz.is_bad_recipient_name(draft_now.get("name"))
        )
        has_delivery = bool(
            draft_now.get("delivery_raw") or draft_now.get("city_ref") or draft_now.get("warehouse_ref")
        )
        if (draft_now.get("items") or []) and has_contact and has_delivery:
            from . import retail as _retail_recap
            await _send_customer_message(
                conv,
                _retail_recap.order_recap(draft_now, history),
                quick_replies=[
                    {"title": "Так ✅", "payload": "ORDER_CONFIRM_YES"},
                    {"title": "Змінити", "payload": "ORDER_CONFIRM_EDIT"},
                ],
            )
            return {"handled": True}
        if draft_now.get("interest_product_id") or (draft_now.get("items") or []):
            await _reply_size_availability(conv, size_pref, draft_now, allow_cross_sell=False)
            return {"handled": True}
        await _send_customer_message(
            conv,
            (style.PHRASES.get("size_already_known") or "Розмір {size} прийняв 👌 Яку модель оформлюємо?").format(
                size=size_pref
            ),
            quick_replies=style.PRODUCT_QUICK,
        )
        return {"handled": True}

    product_hit = await _try_product_from_context(conv, inbound_text, draft_now, context=text)
    if product_hit:
        return product_hit

    if retail.classify_intent(inbound_text) == "stock_ask":
        from . import automation
        # Після відмови від ціни / паузи — не мовчати й не пушити «бажаєте замовити»
        if draft_now.get("pause_sales") and not draft_now.get("out_of_range_notified"):
            sz_pause = known_size or draft_now.get("fit_size")
            if sz_pause:
                await _send_customer_message(
                    conv,
                    f"Раніше орієнтувались на {sz_pause} 👌 "
                    "Якщо знову актуально — напишіть «замовляю», оформимо.",
                    allow_duplicate_cta=True,
                )
            else:
                await _nudge_waiting_measures(conv)
            return {"handled": True}
        if draft_now.get("out_of_range_notified"):
            await _send_customer_message(
                conv,
                style.PHRASES.get("out_of_range_again")
                or "Так, поки максимум 4XL. Можу ще підказати по моделях до 4XL 👌",
                allow_duplicate_cta=True,
            )
            return {"handled": True}
        sz = inventory.extract_size(inbound_text) or known_size
        if sz and sizing.letter_out_of_range(sz):
            draft_now["out_of_range_notified"] = True
            draft_now["pause_sales"] = True
            db.save_draft(conv["id"], draft_now)
            await _send_customer_message(
                conv,
                (style.PHRASES.get("size_letter_oor") or "Зараз максимум 4XL. Розмір {size} немає.").format(
                    size=sz
                ),
            )
            return {"handled": True}
        if not draft_now.get("interest_product_id") and not (draft_now.get("items") or []):
            # Icebreaker «чи є мій розмір» після Meta FAQ — мʼякий пінг, не тиша
            if not automation.should_ask_measurements(conv["id"], draft_now):
                if known_size:
                    await _send_customer_message(
                        conv,
                        (style.PHRASES.get("size_already_known") or style.PHRASES["clarify_product_sized"]).format(
                            size=known_size
                        ),
                        quick_replies=style.PRODUCT_QUICK,
                    )
                    return {"handled": True}
                await _nudge_waiting_measures(conv)
                return {"handled": True}
            await _send_customer_message(
                conv,
                style.PHRASES.get("stock_need_product")
                or "Напишіть модель — перевірю наявність 👌",
                quick_replies=style.PRODUCT_QUICK,
            )
            return {"handled": True}
        if not sz:
            if not automation.should_ask_measurements(conv["id"], draft_now):
                await _nudge_waiting_measures(conv)
                return {"handled": True}
            await _send_customer_message(
                conv,
                style.PHRASES.get("stock_need_size")
                or "Напишіть розмір (S–4XL) або зріст і вагу 👌",
            )
            return {"handled": True}
        # Літера з «чи є L?» завжди оновлює fit_size (навіть якщо був XL зі замірів)
        _remember_fit(conv["id"], size=sz, source="customer")
        draft_now = db.get_draft(conv["id"])
        items = draft_now.get("items") or []
        if not items and draft_now.get("interest_product_id"):
            draft_now["items"] = [{
                "product_id": draft_now["interest_product_id"],
                "name": draft_now.get("interest_product_name"),
                "price": (db.get_catalog_product(int(draft_now["interest_product_id"])) or {}).get("price"),
                "quantity": 1,
                "size": sz,
            }]
        elif items and isinstance(items[0], dict) and items[0].get("size") != sz:
            items[0]["size"] = sz
            draft_now["items"] = items
        db.save_draft(conv["id"], draft_now)
        await _reply_size_availability(conv, sz, draft_now, allow_cross_sell=False)
        return {"handled": True}

    payload_hit = await _handle_payload_shortcuts(conv, text, draft_now, known_size)
    if payload_hit:
        return payload_hit

    # «Так покажіть» після крос-сейлу — не оформлення, а 2 варіанти іншого типу
    if _SHOW_OPTIONS.search(inbound_text) and (
        draft_now.get("cross_sell_offered") or draft_now.get("items")
    ):
        await _send_complement_options(conv, draft_now)
        return {"handled": True}

    # «Так / беру / замовляю» після пропозиції — детерміновано ведемо далі
    if (
        re.search(r"^(так|да|ок|ok|беру|давай|замовляю|хочу|оформлюй)\b", inbound_text, re.I)
        and not _SHOW_OPTIONS.search(inbound_text)
    ):
        items = draft_now.get("items") or []
        from . import assist as _assist_yes
        has_contact = bool(
            draft_now.get("phone")
            and draft_now.get("name")
            and not _assist_yes.is_bad_recipient_name(draft_now.get("name"))
        )
        has_delivery = bool(
            draft_now.get("delivery_raw") or draft_now.get("city_ref") or draft_now.get("warehouse_ref")
        )
        if items and has_contact and has_delivery and not draft_now.get("payment_notified"):
            from . import retail
            # Recap щойно питав «Все вірно?» — будь-яке «так» = підтвердження → оплата
            last_bot = ""
            for m in reversed(history or []):
                if m.get("direction") == "out" and (m.get("text") or "").strip():
                    last_bot = m.get("text") or ""
                    break
            recap_pending = bool(re.search(r"все вірно|перевіримо замовлення", last_bot, re.I))
            if not draft_now.get("order_confirmed") and not recap_pending:
                await _send_customer_message(
                    conv,
                    retail.order_recap(draft_now, history),
                    quick_replies=[
                        {"title": "Так ✅", "payload": "ORDER_CONFIRM_YES"},
                        {"title": "Змінити", "payload": "ORDER_CONFIRM_EDIT"},
                    ],
                )
                return {"handled": True}
            draft_now["order_confirmed"] = True
            db.save_draft(conv["id"], draft_now)
            return await _offer_payment_choice(conv, after_confirm=True)
        if items and not has_contact:
            product = (items[0] or {}).get("name") if isinstance(items[0], dict) else None
            size = known_size or draft_now.get("fit_size")
            await _send_customer_message(
                conv,
                style.order_ready(product=product, size=size),
            )
            return {"handled": True}
        if known_size and not items:
            await _send_customer_message(
                conv,
                style.PHRASES["clarify_product_sized"].format(size=known_size),
                quick_replies=style.PRODUCT_QUICK,
            )
            return {"handled": True}

    # Кнопка / icebreaker / прохання підібрати — без LLM.
    if _wants_size_help(text) and not parsed_now.get("complete"):
        from . import automation
        if known_size:
            # Уже підібрали — не питай зріст знову
            if draft_now.get("interest_product_id") or (draft_now.get("items") or []):
                await _reply_size_availability(conv, known_size, draft_now, allow_cross_sell=False)
            else:
                await _send_customer_message(
                    conv,
                    (style.PHRASES.get("size_already_known") or style.PHRASES["clarify_product_sized"]).format(
                        size=known_size
                    ),
                    quick_replies=style.PRODUCT_QUICK,
                )
            return {"handled": True}
        if draft_now.get("out_of_range_notified"):
            await _send_customer_message(
                conv,
                style.PHRASES.get("out_of_range_again")
                or "Так, поки максимум 4XL. Можу ще підказати по моделях до 4XL 👌",
                allow_duplicate_cta=True,
            )
            return {"handled": True}
        # Meta Ads / page уже попросили зріст — не тиша, а мʼякий пінг (CTA-антидубль обходимо).
        if not automation.should_ask_measurements(conv["id"], draft_now):
            await _nudge_waiting_measures(conv)
            return {"handled": True}
        await _send_customer_message(conv, style.PHRASES["size_ask_fast"])
        return {"handled": True}

    # «Хочу замовити» без розміру — не мовчати й не дублювати size_ask через LLM
    if (
        retail.classify_intent(inbound_text) == "order_start"
        and not parsed_now.get("complete")
        and not known_size
        and not draft_now.get("out_of_range_notified")
    ):
        if draft_now.get("interest_product_id") or (draft_now.get("items") or []):
            await _nudge_waiting_measures(conv)
            return {"handled": True}

    if _needs_product_clarify(text, draft_now, recent_user):
        body = (
            style.PHRASES["clarify_product_sized"].format(size=known_size)
            if known_size
            else style.PHRASES["clarify_product"]
        )
        await _send_customer_message(conv, body, quick_replies=style.PRODUCT_QUICK)
        return {"handled": True}

    if fit_early.get("out_of_range") or fit_early.get("needs_manager"):
        # Лише коли ЦЕ повідомлення — заміри (не «на яку модель» на фоні старих 184/140).
        this_is_measures = bool(
            parsed_now.get("complete")
            or (
                _MEASURE_ONLY.match((text or "").strip())
                and sizing.parse_measurements(*recent_user[-2:]).get("complete")
            )
        )
        if this_is_measures:
            draft_oor = db.get_draft(conv["id"])
            if draft_oor.get("out_of_range_notified"):
                await _send_customer_message(
                    conv,
                    style.PHRASES.get("out_of_range_again")
                    or "Так, поки максимум 4XL. Можу ще підказати по моделях до 4XL 👌",
                )
                return {"handled": True}
            draft_oor["out_of_range_notified"] = True
            draft_oor["out_of_range_reason"] = (fit_early.get("reason") or "")[:200]
            draft_oor["pause_sales"] = True
            db.save_draft(conv["id"], draft_oor)
            await _escalate(
                conv,
                fit_early.get("reason") or "розмір поза рядом / потрібен менеджер",
                fit_early.get("say") or style.PHRASES["size_too_big"],
                keep_bot=True,
            )
            return {"handled": True}
    # Чисті заміри / відповідь на прохання зросту-ваги — шаблон менеджера, без LLM.
    parsed_inbound = sizing.parse_measurements(inbound_text)
    measures_ready = bool(
        parsed_inbound.get("complete")
        or parsed_now.get("complete")
        or (_bot_asked_measurements(history) and bool(re.search(r"\d", inbound_text)))
    )
    # Модель у тому ж повідомленні («170 68 + BRAVO») — не блокувати прямий розмір
    can_direct_size = (
        fit_early.get("ok")
        and fit_early.get("size")
        and not fit_early.get("out_of_range")
        and not re.search(r"цін|скільки|грн|є в наявност|колір|фото", inbound_text, re.I)
        and measures_ready
    )
    if can_direct_size:
        parsed_fit = fit_early.get("parsed") or sizing.parse_measurements(*recent_user)
        draft_now = db.get_draft(conv["id"])
        # «Прислали L, потрібен більший» → XL важливіший за сітку зі зросту/ваги
        exchange_bump = (
            draft_now.get("fit_size")
            if draft_now.get("exchange_pending") and draft_now.get("size_source") == "exchange_bump"
            else None
        )
        use_size = exchange_bump or fit_early.get("size")
        _remember_fit(
            conv["id"],
            size=use_size,
            height_cm=parsed_fit.get("height_cm"),
            weight_kg=parsed_fit.get("weight_kg"),
            alt=fit_early.get("alt"),
        )
        draft_now = db.get_draft(conv["id"])
        if exchange_bump:
            draft_now["size_source"] = "exchange_bump"
            draft_now["fit_size"] = exchange_bump
            db.save_draft(conv["id"], draft_now)
        # Якщо вже обрана модель (пост/interest) — піднімаємо в items з розміром
        if not (draft_now.get("items") or []) and draft_now.get("interest_product_id"):
            draft_now["items"] = [{
                "product_id": draft_now["interest_product_id"],
                "name": draft_now.get("interest_product_name"),
                "price": None,
                "quantity": 1,
                "size": use_size,
            }]
            # ціна з каталогу
            prod = db.get_catalog_product(int(draft_now["interest_product_id"]))
            if prod:
                draft_now["items"][0]["name"] = prod.get("name") or draft_now["items"][0]["name"]
                draft_now["items"][0]["price"] = prod.get("price")
            db.save_draft(conv["id"], draft_now)
        if draft_now.get("exchange_pending"):
            return await _finish_exchange_with_size(conv, use_size, draft_now)
        await _reply_size_availability(conv, use_size, draft_now)
        return {"handled": True}
    if not cfg.openai_api_key:
        return None
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=cfg.openai_api_key)
    params = agent_params()
    gr_reason = guardrails.input_blocked(text, enabled=params["input_guardrails"])
    if gr_reason:
        await _send_customer_message(conv, guardrails.input_fallback_message(gr_reason))
        db.log_agent_turn(
            conv["id"],
            guardrail=gr_reason,
            prompt_version=prompts.PROMPT_VERSION,
        )
        return {"handled": True}
    turn_started = time.time()
    tools_used: list[str] = []
    messages = [{"role": "system", "content": system_prompt(params)}]
    window = params["memory_messages"]
    if params["memory_enabled"]:
        try:
            note = await _refresh_memory(client, params, conv["id"], history)
            if note:
                messages.append({"role": "system", "content": note})
        except Exception:
            log.exception("memory")
    for m in history[-window:]:
        role = "assistant" if m.get("direction") == "out" else "user"
        body = (m.get("text") or "").strip()
        if body:
            messages.append({"role": role, "content": body[:1500]})
    if not messages or messages[-1].get("content") != text:
        messages.append({"role": "user", "content": text})
    ctx = ""
    facts = ""
    try:
        ctx = knowledge.context_for(text)
        messages.append({"role": "system", "content": ctx})
    except Exception:
        log.exception("knowledge context")
    try:
        facts = await _prefetch(text)
        if facts:
            messages.append({"role": "system", "content": facts})
    except Exception:
        log.exception("prefetch")
    allowed_prices = _money(ctx) | _money(facts)
    allowed_pct = _percents(ctx) | _percents(facts)
    try:
        for article in knowledge.search(text, 3):
            allowed_prices |= _money(article.get("body") or "")
            allowed_pct |= _percents(article.get("body") or "")
    except Exception:
        log.exception("allowed facts")
    if any((m.get("direction") == "out" and (m.get("text") or "").strip()) for m in history):
        messages.append({
            "role": "system",
            "content": (
                "У цьому чаті ти вже відповідав. Не вітайся знову і не представляйся. "
                "Ціни з попередніх своїх повідомлень не повторюй, якщо їх немає у свіжих фактах."
            ),
        })
    draft = db.get_draft(conv["id"])
    try:
        from . import retail
        messages.append({"role": "system", "content": retail.enrich_system_retail_block(draft)})
    except Exception:
        log.exception("retail stage")
    if draft:
        messages.append({"role": "system", "content": "Поточна чернетка: " + _trim(draft, 1200)})
        allowed_prices |= _money(_trim(draft, 1200))
        if draft.get("fit_size") and not draft.get("pause_sales"):
            bits = [f"підібраний розмір {draft['fit_size']}"]
            if draft.get("height_cm") and draft.get("weight_kg"):
                bits.append(f"зріст {draft['height_cm']} / вага {draft['weight_kg']}")
            messages.append({
                "role": "system",
                "content": (
                    "Уже відомо: " + ", ".join(bits) + ". "
                    "Згадуй розмір лише якщо клієнт зараз про товар або замовлення. "
                    "Не проси ПІБ, якщо він не погодився оформлювати. "
                    "Вибачення, відмова від ціни і «+» після менеджера — не продаж."
                ),
            })
    recent_user = _recent_user_texts(history, text, 6)
    hint = inventory.message_hints("\n".join(recent_user[-3:]), draft=draft)
    if hint:
        messages.append({"role": "system", "content": hint})
    fit = sizing.suggest_from_text(*recent_user[-3:])
    if fit.get("ok") and fit.get("size") and not draft.get("fit_size"):
        messages.append({
            "role": "system",
            "content": (
                f"Підбір розміру (логіка менеджерів 13pm): {fit.get('size')}"
                + (f", альтернатива {fit.get('alt')}" if fit.get("alt") else "")
                + ". Виклич suggest_size, щоб зберегти в чернетку, або одразу check_stock."
            ),
        })
    messages.append({"role": "system", "content": humanize.llm_human_hints(draft, history)})
    if understood.get("ok"):
        messages.append({
            "role": "system",
            "content": "Розуміння цього ходу (модель, не regex): " + json.dumps(understood, ensure_ascii=False),
        })

    already_sent = False
    photos_sent = False
    turn = {"sent": False, "user_text": text}
    stage = retail.order_stage(draft)
    active_tools = (
        agent_tools.select_tools(stage, TOOLS)
        if params["stage_tool_filter"]
        else TOOLS
    )
    messages.append({
        "role": "system",
        "content": f"Стадія {stage}: доступні інструменти цього ходу — "
        f"{', '.join((t.get('function') or {}).get('name') for t in active_tools)}.",
    })
    max_loops = params["max_tool_loops"]
    loop_count = 0
    for _ in range(max_loops):
        loop_count += 1
        resp = await client.chat.completions.create(
            model=params["model"],
            messages=messages,
            tools=active_tools,
            **_completion_kwargs(
                params["model"],
                max_tokens=params["max_tokens"],
                temperature=params["temperature"],
                top_p=params["top_p"],
            ),
        )
        msg = resp.choices[0].message
        if not msg.tool_calls:
            if already_sent:
                return {"handled": True}
            cleaned = await _scrub(
                client, _plain(msg.content or ""), allowed_prices, allowed_pct, photos_sent, params["model"],
            )
            cleaned = guardrails.finalize_output(cleaned)
            if cleaned:
                await _send_customer_message(conv, cleaned)
            db.log_agent_turn(
                conv["id"],
                model=params["model"],
                loops=loop_count,
                tools=tools_used,
                prompt_version=prompts.PROMPT_VERSION,
                latency_ms=int((time.time() - turn_started) * 1000),
            )
            log.info(
                "agent turn %s",
                guardrails.summarize_turn(
                    model=params["model"],
                    loops=loop_count,
                    tools_used=tools_used,
                    guardrail=None,
                    prompt_version=prompts.PROMPT_VERSION,
                ),
            )
            return {"handled": True}
        messages.append({
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in msg.tool_calls
            ],
        })
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except ValueError:
                args = {}
            tool_name = tc.function.name
            tools_used.append(tool_name)
            result = await _tool(tool_name, args, conv, inbound_mid, turn)
            blob = _trim(result)
            allowed_prices |= _money(blob)
            allowed_pct |= _percents(blob)
            if tc.function.name in ("send_customer_message", "create_payment") and result.get("ok"):
                already_sent = True
            if result.get("sent_to_customer"):
                already_sent = True
            if tc.function.name == "send_product_photos" and result.get("ok") and result.get("sent"):
                photos_sent = True
                already_sent = True  # не дублювати ще один текст після фото
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": blob,
            })
    if already_sent:
        db.log_agent_turn(
            conv["id"],
            model=params["model"],
            loops=loop_count,
            tools=tools_used,
            prompt_version=prompts.PROMPT_VERSION,
            latency_ms=int((time.time() - turn_started) * 1000),
        )
        return {"handled": True}
    db.log_agent_turn(
        conv["id"],
        model=params["model"],
        loops=loop_count,
        tools=tools_used,
        guardrail="loop_exhausted",
        prompt_version=prompts.PROMPT_VERSION,
        latency_ms=int((time.time() - turn_started) * 1000),
    )
    return "Зараз не можу завершити відповідь. Напишіть, будь ласка, ще раз коротко, що потрібно."
