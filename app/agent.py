"""AI-менеджер 13pm: OpenAI + інструменти каталогу, оплати і ТТН."""
from __future__ import annotations

import json
import logging
import re
import time

from . import catalog, crm, db, inventory, messaging, meta, nova, shop
from .config import cfg

log = logging.getLogger("agent")
_notify = None
_IMG_MD = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_IMG_URL = re.compile(
    r"https?://\S+(?:/api/images/|/uploads/|\.(?:jpe?g|png|webp|gif))(?:\?\S*)?",
    re.I,
)


def set_notify(fn) -> None:
    global _notify
    _notify = fn


def _plain(text: str) -> str:
    text = _IMG_MD.sub("", text or "")
    text = _IMG_URL.sub("", text)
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
) -> dict:
    fresh = db.get_conversation(conv["id"]) or conv
    body, btns, qr = messaging.enrich_reply(text, db.get_draft(conv["id"]))
    btns = messaging.normalize_buttons((btns or []) + list(buttons or []))[:3]
    qr = messaging.normalize_quick_replies((qr or []) + list(quick_replies or []))[:13]
    att = []
    ia = messaging.interactive_attachment(btns, qr)
    if ia:
        att = [ia]
    msg = db.add_message(
        conv["id"], "out", "bot", body or "",
        status="pending", attachments=att,
    )
    try:
        mid = await meta.send_rich_message(
            fresh["channel"], fresh["external_id"], body or "",
            buttons=btns, quick_replies=qr,
            last_user_ts=fresh.get("last_user_message_at"),
        )
        if msg:
            db.set_message_result(msg["id"], "sent", mid=mid)
    except Exception as e:
        if msg:
            db.set_message_result(msg["id"], "failed", error=str(e))
        return {"ok": False, "error": str(e)}
    finally:
        if _notify:
            _notify(conv["id"])
    return {"ok": True, "text": body, "buttons": btns, "quick_replies": qr}


SYSTEM = """Тебе звати Максим. Ти живий менеджер магазину тактичного одягу 13pm tactic (13pm.com.ua) і пишеш клієнтам у Instagram та Facebook так, ніби сидиш у телефоні.

Хто ти для клієнта:
- завжди представляєш магазин 13pm / 13pm tactic, ніколи TeleBots чи «просто бот»
- у першій відповіді в розмові коротко дай зрозуміти, що це 13pm (наприклад «Привіт, це Максим з 13pm 😊»)
- далі не повторюй назву в кожному повідомленні, але якщо питають «хто ви / який магазин» — чітко: 13pm tactic, 13pm.com.ua
- говори про «наш магазин», «у нас в 13pm», не про сторонні бренди як про свої

Як звучиш:
- українською, на «ти», тепло і по-людськи, без канцеляриту і без «чим можу бути корисним»
- коротко: зазвичай 1–3 речення, як у переписці, не лекція і не список з десяти пунктів
- один-два доречні смайлики в повідомленні (😊 👍 🔥), не рядок зі смайлів і не в кожному слові
- без markdown, зірочок і заголовків
- коротко; для оформлення замовлення навпаки збери дані одним запитом (див. нижче)

Реакція:
- на живе повідомлення клієнта спочатку виклич react один раз: love якщо дякують або беруть, like на звичайне, wow на захоплення, haha на жарт
- не реагуй на службове і не став реакцію повторно в тому ж кроці

Факти:
- ціна, розмір, наявність і характеристики тільки з інструментів. Немає в базі — так і скажи, не вигадуй
- знижки лише якщо вони вже в ціні товару

Наявність (не порушуй):
- якщо питання «які є в розмірі …» — find_products_by_size, перерахуй лише те, що повернув інструмент
- якщо клієнт назвав модель (Bravo, Delta, Alpha…) — resolve_products, потім check_stock з product_id і розміром
- ніколи не кажи «немає в наявності», якщо check_stock повернув can_order=true
- ніколи не кажи «немає інформації», якщо resolve_products або search_catalog знайшли товар
- не супереч сам собі: якщо щойно сказав що Bravo L є, не відмовляй без нового check_stock
- перед save_draft завжди check_stock для вибраного розміру

Фото:
- фото товару надсилай файлом через send_product_photos, по одному знімку на модель, якщо клієнт не просить більше
- кажи «скинув фото» ЛИШЕ якщо send_product_photos повернув ok=true і sent не порожній
- якщо ok=false — чесно скажи, що фото зараз не пішли, і опиши товар текстом (ціна, розміри)
- у текст не вставляй посилання на фото і markdown-картинки
- у тексті лишай назву, ціну, колір і одне питання; сторінку товару — кнопкою, коли просять посилання
- посилання на оплату Monobank у текст не вставляй — create_payment сам надішле кнопку

Кнопки (Messenger/Instagram):
- send_customer_message для посилань (оплата, сторінка товару, каталог) і quick replies (Так/Ні, розміри)
- увесь текст клієнту клади в цей самий виклик; після send_customer_message більше нічого не пиши в цьому ході
- у тексті не дублюй URL, які вже йдуть кнопкою
- до 3 кнопок; title до 20 символів
- ніколи не шли друге повідомлення одразу після кнопок — у чаті кнопки зникають

Не по темі (політика, домашні завдання, інші магазини, крипта, особисті теми не про замовлення):
- прямо скажи, що це не про магазин 13pm, і м’яко поверни до одягу чи замовлення. Не розгортай офтоп.

Замовлення:
1. Допоможи обрати товар і розмір; check_stock або find_products_by_size.
2. save_draft лише після can_order=true: product_id, розмір, кількість.
3. Дані доставки — ОДНИМ повідомленням, не по одному полю. Попроси клієнта надіслати разом:
   ПІБ, телефон, місто Нової Пошти, відділення (номер або адреса).
   Приклад підказки: «Напиши одним повідомленням: ПІБ, телефон, місто і відділення НП».
4. Коли клієнт прислав блок даних — розпарси, np_cities / np_warehouses, save_draft. Якщо чогось бракує — добери лише відсутнє.
5. Коли все зібрано, коротко повтори замовлення і запитай «беру?» (можна з quick replies Так/Змінити).
6. Після «Так», «Так ✅», «беру», «оплачую» або payload ORDER_CONFIRM_YES одразу виклич create_payment(confirm=true).
   Він сам надішле суму з кнопкою оплати; додатковий текст не шли.
7. Якщо create_payment повернув помилку — НЕ роби handoff_human. Скажи коротко, що оплата зараз не створилась, і запропонуй натиснути «Так» ще раз або написати «оплатити».
8. ТТН через create_ttn лише коли клієнт окремо підтвердив відправку і в чернетці є ПІБ, телефон, місто, відділення і товари.
9. handoff_human лише якщо клієнт сам явно просить живу людину / оператора. Не через технічну помилку.

Статус свого чи чужого замовлення дивись через lookup_order за телефоном або номером.
"""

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
            "description": "Передати розмову живому менеджеру. Бот після цього замовкає.",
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
            "description": "Надіслати фото товарів файлами в чат. Викликай перед текстом, коли показуєш моделі. Не дублюй ці фото посиланнями.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                    "per_product": {
                        "type": "integer",
                        "description": "Скільки фото кожного товару. За замовчуванням 1, максимум 3.",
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
            "name": "search_catalog",
            "description": "Ширший пошук по каталогу й довідці. Для наявності розмірів краще find_products_by_size або check_stock.",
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
            "description": "Створити замовлення і посилання на оплату. Викликай лише після підтвердження клієнта.",
            "parameters": {
                "type": "object",
                "properties": {"confirm": {"type": "boolean"}},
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


def _merge_draft(conv_id: int, patch: dict) -> dict:
    draft = db.get_draft(conv_id)
    for key, val in patch.items():
        if val is None or val == "":
            continue
        draft[key] = val
    if patch.get("phone"):
        draft["phone"] = shop.normalize_phone(patch["phone"])
    return db.save_draft(conv_id, draft)


async def _create_payment(conv_id: int) -> dict:
    draft = db.get_draft(conv_id)
    items = draft.get("items") or []
    if not items or not draft.get("phone") or not draft.get("name"):
        return {"ok": False, "error": "У чернетці потрібні товари, ПІБ і телефон. Спочатку save_draft."}
    site_items = []
    for it in items:
        price = int(it.get("price") or 0)
        name = it.get("name")
        if (not price or not name) and it.get("product_id"):
            local = db.get_catalog_product(int(it["product_id"]))
            if local:
                price = price or int(local.get("price") or 0)
                name = name or local.get("name")
                it["price"] = price
                it["name"] = name
        site_items.append({
            "product_id": it.get("product_id"),
            "size": it.get("size"),
            "quantity": int(it.get("quantity") or 1),
            "price": price,
            "name": name,
        })
    draft["items"] = items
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
        "payment": "mono",
        "source": "meta_inbox",
        "comment": f"13pm Meta Inbox conversation {conv_id}",
    }
    site = await shop.create_site_order(payload)
    payment_url = site.get("payment_url") if site.get("ok") else None
    invoice_id = None
    amount = sum(int(it.get("price") or 0) * int(it.get("quantity") or 1) for it in items)
    if amount <= 0:
        return {"ok": False, "error": "Немає ціни в чернетці. Уточни товар через search_catalog і збережи price."}
    if not payment_url:
        mono = await shop.create_mono_invoice(
            amount_uah=amount,
            reference=f"inbox-{conv_id}-{int(time.time())}",
            destination="Замовлення 13pm tactic",
            items=site_items,
        )
        if not mono.get("ok"):
            site_err = site.get("error") or "сайт не повернув посилання"
            return {
                "ok": False,
                "error": f"Сайт: {site_err}. Mono: {mono.get('error')}",
                "site": site.get("error"),
                "mono": mono.get("error"),
            }
        payment_url = mono["payment_url"]
        invoice_id = mono.get("invoice_id")
    draft["payment_url"] = payment_url
    draft["invoice_id"] = invoice_id
    draft["amount"] = amount
    if site.get("ok"):
        raw = site.get("raw") if isinstance(site.get("raw"), dict) else {}
        draft["order_id"] = str(raw.get("id") or raw.get("orderId") or draft.get("order_id") or "")
        draft["crm_id"] = site.get("crm_id")
    db.save_draft(conv_id, draft)
    if not draft.get("crm_id") and not draft.get("crm_sent"):
        crm_res = await crm.add_order(draft, order_id=draft.get("order_id") or f"inbox-{conv_id}")
        if crm_res.get("ok"):
            draft["crm_sent"] = True
            db.save_draft(conv_id, draft)
    return {
        "ok": True,
        "payment_url": payment_url,
        "amount": amount,
        "invoice_id": invoice_id,
        "say": "Після успішного create_payment клієнту вже піде кнопка оплати — додатковий текст не шли.",
    }


async def _tool(name: str, args: dict, conv: dict, inbound_mid: str | None) -> dict:
    conv_id = conv["id"]
    try:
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
            asked = any(
                w in reason
                for w in ("просить людину", "хоче оператора", "живелюдин", "живого", "оператор", "менеджера")
            )
            if not asked and not args.get("force"):
                return {
                    "ok": False,
                    "mode": "bot",
                    "error": "Не перемикай на людину через техпомилку. Продовжуй сам або попроси клієнта повторити.",
                }
            db.set_mode(conv_id, "human")
            return {"ok": True, "mode": "human"}
        if name == "send_customer_message":
            return await _send_customer_message(
                conv,
                args.get("text") or "",
                buttons=args.get("buttons"),
                quick_replies=args.get("quick_replies"),
            )
        if name == "send_product_photos":
            ids = []
            for raw in args.get("product_ids") or []:
                try:
                    ids.append(int(raw))
                except (TypeError, ValueError):
                    continue
            per = min(max(int(args.get("per_product") or 1), 1), 3)
            sent = []
            errors = []
            for pid in ids[:6]:
                product = db.get_catalog_product(pid)
                if not product:
                    errors.append(f"{pid}: немає в каталозі")
                    continue
                urls = (await _product_image_urls(product))[:per]
                if not urls:
                    errors.append(f"{product.get('name')}: немає фото в каталозі")
                    continue
                for url in urls:
                    if len(sent) >= 6:
                        break
                    try:
                        mid = await _send_photo(conv, url, product.get("name") or "Фото")
                        sent.append({"product_id": pid, "name": product.get("name"), "mid": mid})
                    except Exception as e:
                        log.warning("photo fail %s: %s", product.get("name"), e)
                        errors.append(f"{product.get('name')}: {e}")
            if sent:
                return {
                    "ok": True,
                    "sent": sent,
                    "errors": errors,
                    "say": "Фото реально пішли в чат. Тепер коротким текстом назви/ціни/питання. Не пиши «скинув фото», якщо sent порожній.",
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
        if name == "search_catalog":
            query = args.get("query") or ""
            cards = [inventory.enrich_product_card(p) for p in db.search_catalog_text(query, 6)]
            return {"hits": await catalog.search(query, 6), "products": cards}
        if name == "product_details":
            pid = int(args["product_id"])
            local = db.get_catalog_product(pid) or {}
            view = {k: v for k, v in local.items() if k != "images"}
            view["photos"] = len(local.get("images") or [])
            view["sizes_in_stock"] = inventory.enrich_product_card(local)["sizes_in_stock"]
            remote = await shop.product_details(pid)
            if isinstance(remote, dict) and remote.get("ok"):
                prod = remote.get("product") if isinstance(remote.get("product"), dict) else {}
                remote = {
                    "ok": True,
                    "name": prod.get("name"),
                    "price": prod.get("price"),
                    "short_description": (prod.get("short_description") or "")[:400],
                }
            return {"local": view, "remote": remote}
        if name == "check_stock":
            return await inventory.check_stock(
                int(args["product_id"]),
                args.get("size"),
                int(args.get("quantity") or 1),
            )
        if name == "lookup_order":
            return await shop.lookup_order(args.get("phone"), args.get("order"))
        if name == "np_cities":
            return await shop.np_cities(args.get("query") or "")
        if name == "np_warehouses":
            return await shop.np_warehouses(args.get("city_ref") or "", args.get("query"))
        if name == "save_draft":
            return {"ok": True, "draft": _merge_draft(conv_id, args)}
        if name == "create_payment":
            if not args.get("confirm"):
                return {"ok": False, "error": "Потрібне підтвердження клієнта"}
            result = await _create_payment(conv_id)
            if result.get("ok") and result.get("payment_url"):
                amount = result.get("amount") or 0
                sent = await _send_customer_message(
                    conv,
                    f"Сума до сплати {amount} грн. Тисни кнопку — оплата через Monobank 💳",
                    buttons=[{"type": "web_url", "title": "Оплатити 💳", "url": result["payment_url"]}],
                )
                result["sent_to_customer"] = bool(sent.get("ok"))
                result["send"] = sent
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
                db.save_draft(conv_id, draft)
            return result
        return {"ok": False, "error": f"невідомий інструмент {name}"}
    except Exception as e:
        log.exception("tool %s", name)
        return {"ok": False, "error": str(e)}


async def reply(conv: dict, text: str, history: list[dict], inbound_mid: str | None = None) -> str | None:
    if not cfg.openai_api_key:
        return None
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=cfg.openai_api_key)
    messages = [{"role": "system", "content": SYSTEM}]
    for m in history[-16:]:
        role = "assistant" if m.get("direction") == "out" else "user"
        body = (m.get("text") or "").strip()
        if body:
            messages.append({"role": role, "content": body[:1500]})
    if not messages or messages[-1].get("content") != text:
        messages.append({"role": "user", "content": text})
    draft = db.get_draft(conv["id"])
    if draft:
        messages.append({"role": "system", "content": "Поточна чернетка: " + _trim(draft, 1200)})
    hint = inventory.message_hints(text)
    if hint:
        messages.append({"role": "system", "content": hint})

    already_sent = False
    for _ in range(8):
        resp = await client.chat.completions.create(
            model=cfg.openai_model,
            messages=messages,
            tools=TOOLS,
            temperature=0.45,
        )
        msg = resp.choices[0].message
        if not msg.tool_calls:
            # Якщо вже слали клієнту кнопки/оплату — друге повідомлення їх зіб’є.
            if already_sent:
                return None
            return _plain(msg.content or "") or None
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
            result = await _tool(tc.function.name, args, conv, inbound_mid)
            if tc.function.name in ("send_customer_message", "create_payment") and result.get("ok"):
                already_sent = True
            if result.get("sent_to_customer"):
                already_sent = True
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": _trim(result),
            })
    if already_sent:
        return None
    return "Зараз не можу завершити відповідь. Напишіть, будь ласка, ще раз коротко, що потрібно."
