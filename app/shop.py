"""Клієнт публічного API магазину 13pm: каталог, наявність, замовлення, Нова Пошта."""
from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from .config import cfg

log = logging.getLogger("shop")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(40.0, connect=10.0), follow_redirects=True)


def _headers() -> dict[str, str]:
    h = {"Accept": "application/json"}
    if cfg.site_agent_api_key:
        h["Authorization"] = f"Bearer {cfg.site_agent_api_key}"
    return h


def product_url(slug: str | None, product_id: int | None = None) -> str:
    if slug:
        return f"{cfg.site_url}/product/{slug}"
    if product_id:
        return f"{cfg.site_url}/catalog"
    return cfg.site_url


def normalize_phone(raw: str | None) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("380") and len(digits) >= 12:
        return digits[:12]
    if digits.startswith("80") and len(digits) >= 11:
        return "3" + digits[:11]
    if digits.startswith("0") and len(digits) >= 10:
        return "38" + digits[:10]
    return digits


async def fetch_catalog_feed() -> list[dict]:
    async with _client() as c:
        r = await c.get(f"{cfg.site_url}/feed/catalog", headers={"Accept": "application/json"})
        r.raise_for_status()
        data = r.json()
    if isinstance(data, dict):
        items = data.get("products") or data.get("items") or data.get("data") or []
    else:
        items = data or []
    return items if isinstance(items, list) else []


async def fetch_store() -> dict:
    async with _client() as c:
        r = await c.get(f"{cfg.site_url}/api/store", headers=_headers())
        r.raise_for_status()
        return r.json()


async def fetch_page_text(path: str) -> str:
    section = await fetch_page_section(path, "")
    return section


def _html_to_text(html: str) -> str:
    import html as html_lib

    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?is)<br\s*/?>", "\n", text)
    text = re.sub(r"(?is)</(p|div|li|h1|h2|h3|tr|section|article)>", "\n", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    lines = []
    for line in text.splitlines():
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


async def fetch_page_section(path: str, start: str = "") -> str:
    """Текст сторінки без меню. start — заголовок, з якого починається зміст."""
    async with _client() as c:
        r = await c.get(f"{cfg.site_url}{path}", headers={"Accept": "text/html"})
        if r.status_code >= 400:
            return ""
        html = r.text
    blob = _html_to_text(html)
    if not start:
        return blob[:6000]
    positions = []
    cursor = 0
    while True:
        found = blob.find(start, cursor)
        if found < 0:
            break
        positions.append(found)
        cursor = found + len(start)
    if not positions:
        return ""
    chosen = positions[-1]
    for index in positions:
        window = blob[index:index + 220]
        if "Меню" in window or "Каталог та розділи" in window:
            continue
        chosen = index
        break
    body = blob[chosen:]
    for marker in ("Підписатися на розсилку", "created by telebots"):
        cut = body.find(marker)
        if cut > 500:
            body = body[:cut]
    return body[:5000].strip()


async def product_details(product_id: int) -> dict:
    async with _client() as c:
        r = await c.get(f"{cfg.site_url}/api/products/{product_id}", headers=_headers())
        if r.status_code >= 400:
            return {"ok": False, "error": r.text[:300]}
        return {"ok": True, "product": r.json()}


async def check_stock(product_id: int, size: str | None = None, quantity: int = 1) -> dict:
    params: dict[str, Any] = {"product_id": product_id, "quantity": quantity}
    if size:
        params["size"] = size
    async with _client() as c:
        r = await c.get(f"{cfg.site_url}/api/products/check-stock", params=params, headers=_headers())
        data = r.json() if r.content else {}
        if r.status_code >= 400:
            return {"ok": False, "error": (data.get("error") if isinstance(data, dict) else None) or r.text[:300]}
        return {"ok": True, "stock": data}


async def lookup_order(phone: str | None = None, order: str | None = None) -> dict:
    params: dict[str, str] = {}
    if phone:
        params["phone"] = normalize_phone(phone)
    if order:
        params["order"] = str(order).strip()
    if cfg.site_agent_api_key:
        params["key"] = cfg.site_agent_api_key
    if not params.get("phone") and not params.get("order"):
        return {"ok": False, "error": "Потрібен телефон або номер замовлення"}
    async with _client() as c:
        r = await c.get(f"{cfg.site_url}/api/orders/lookup", params=params, headers=_headers())
        data = r.json() if r.content else {}
        if r.status_code >= 400:
            err = data.get("error") if isinstance(data, dict) else None
            return {"ok": False, "error": err or r.text[:300]}
        return {"ok": True, "result": data}


def _np_list(payload: Any, key: str) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        raw = payload.get(key) or payload.get("data") or []
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)]
    return []


async def _np_cities_direct(query: str) -> list[dict]:
    """Фолбек напряму в API Нової Пошти, якщо сайт повертає порожньо."""
    if not cfg.nova_api_key or not (query or "").strip():
        return []
    body = {
        "apiKey": cfg.nova_api_key,
        "modelName": "Address",
        "calledMethod": "searchSettlements",
        "methodProperties": {"CityName": query.strip(), "Limit": "10"},
    }
    try:
        async with _client() as c:
            r = await c.post("https://api.novaposhta.ua/v2.0/json/", json=body)
            data = r.json() if r.content else {}
    except httpx.HTTPError:
        return []
    out: list[dict] = []
    for block in data.get("data") or []:
        for item in (block.get("Addresses") or []) if isinstance(block, dict) else []:
            if not isinstance(item, dict):
                continue
            ref = item.get("DeliveryCity") or item.get("Ref")
            name = item.get("Present") or item.get("MainDescription") or item.get("SettlementName")
            if ref and name:
                out.append({"ref": ref, "name": name})
    return out[:10]


async def np_cities(query: str) -> dict:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Порожній запит міста", "cities": []}
    # Сайт 13pm очікує саме ?q=
    async with _client() as c:
        r = await c.get(
            f"{cfg.site_url}/api/nova-poshta/cities",
            params={"q": q},
            headers=_headers(),
        )
        data = r.json() if r.content else {}
        if r.status_code >= 400:
            return {"ok": False, "error": r.text[:300], "cities": []}
    cities = _np_list(data, "cities")
    if not cities:
        cities = await _np_cities_direct(q)
        if cities:
            return {"ok": True, "cities": cities, "source": "nova_api"}
        return {"ok": True, "cities": [], "hint": "Уточни назву міста (наприклад «Київ»)."}
    return {
        "ok": True,
        "cities": [{"ref": c.get("ref"), "name": c.get("name") or c.get("description")} for c in cities if c.get("ref")],
        "source": "site",
    }


async def _np_warehouses_direct(city_ref: str, query: str | None = None) -> list[dict]:
    """Фолбек: відділення напряму з API НП, якщо сайт порожній."""
    if not cfg.nova_api_key or not (city_ref or "").strip():
        return []
    props: dict[str, Any] = {
        "CityRef": city_ref.strip(),
        "Limit": "50",
    }
    q = (query or "").strip()
    if q:
        props["FindByString"] = q
    body = {
        "apiKey": cfg.nova_api_key,
        "modelName": "Address",
        "calledMethod": "getWarehouses",
        "methodProperties": props,
    }
    try:
        async with _client() as c:
            r = await c.post("https://api.novaposhta.ua/v2.0/json/", json=body)
            data = r.json() if r.content else {}
    except httpx.HTTPError:
        return []
    out: list[dict] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        ref = item.get("Ref")
        name = item.get("Description") or item.get("DescriptionRu")
        num = item.get("Number")
        if ref and name:
            out.append({"ref": ref, "name": name, "number": num})
    if q and out:
        # Точне відділення за номером, якщо передали «24»
        exact = [w for w in out if str(w.get("number") or "") == q]
        if exact:
            return exact
    return out[:30]


async def np_warehouses(city_ref: str, query: str | None = None) -> dict:
    ref = (city_ref or "").strip()
    if not ref:
        return {"ok": False, "error": "Потрібен city_ref", "warehouses": []}
    params: dict[str, Any] = {"cityRef": ref}
    if (query or "").strip():
        params["q"] = query.strip()
    async with _client() as c:
        r = await c.get(
            f"{cfg.site_url}/api/nova-poshta/warehouses",
            params=params,
            headers=_headers(),
        )
        data = r.json() if r.content else {}
        if r.status_code >= 400:
            return {"ok": False, "error": r.text[:300], "warehouses": []}
    warehouses = _np_list(data, "warehouses")
    rows = [
        {
            "ref": w.get("ref"),
            "name": w.get("description") or w.get("name"),
            "number": w.get("number"),
        }
        for w in warehouses[:30]
        if w.get("ref")
    ]
    if not rows:
        rows = await _np_warehouses_direct(ref, query)
        if rows:
            return {"ok": True, "warehouses": rows, "source": "nova_api"}
    return {"ok": True, "warehouses": rows, "source": "site"}


def _payment_url(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    for key in ("pageUrl", "invoiceUrl", "paymentUrl", "payment_url", "payUrl", "checkoutUrl"):
        val = data.get(key)
        if isinstance(val, str) and val.startswith("http"):
            return val
    for nest in ("payment", "invoice", "mono", "order"):
        found = _payment_url(data.get(nest))
        if found:
            return found
    return None


def _invoice_id(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    for key in ("invoiceId", "invoice_id", "monoInvoiceId", "mono_invoice_id"):
        val = data.get(key)
        if val:
            return str(val)
    for nest in ("payment", "invoice", "mono", "order"):
        found = _invoice_id(data.get(nest))
        if found:
            return found
    from .mono import invoice_id_from_url
    return invoice_id_from_url(_payment_url(data))


def _crm_id(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    for key in ("crm_id", "crmId", "lp_crm_id", "order_id"):
        if data.get(key):
            return str(data[key])
    nested = data.get("crm") or data.get("lp")
    if isinstance(nested, dict) and nested.get("id"):
        return str(nested["id"])
    return None


async def create_site_order(payload: dict) -> dict:
    """POST /api/orders сайту 13pm. Приймає і внутрішній payload інбоксу, і вже готове тіло сайту."""
    body = _site_order_body(payload)
    async with _client() as c:
        r = await c.post(f"{cfg.site_url}/api/orders", json=body, headers=_headers())
        data = r.json() if r.content else {}
        if r.status_code >= 400:
            err = None
            if isinstance(data, dict):
                err = data.get("error") or data.get("message") or data.get("details")
            return {"ok": False, "status": r.status_code, "error": err or r.text[:400], "raw": data}
        raw = data if isinstance(data, dict) else {"raw": data}
        return {
            "ok": True,
            "raw": raw,
            "payment_url": _payment_url(raw),
            "invoice_id": _invoice_id(raw),
            "crm_id": _crm_id(raw),
            "order_id": (data.get("orderId") or data.get("id")) if isinstance(data, dict) else None,
        }


def _order_payment_type(payload: dict) -> str:
    raw = str(payload.get("payment_type") or payload.get("payment") or "full").lower()
    if raw in {"cod", "postpay", "cash", "cash_on_delivery", "післяплата"}:
        return "cod"
    if raw == "prepay":
        return "prepay"
    return "full"


def _site_order_body(payload: dict) -> dict:
    if payload.get("customer_name") and payload.get("phone_number") and payload.get("items"):
        body = dict(payload)
        body.setdefault("payment_type", _order_payment_type(payload))
        body.setdefault("delivery_method", "nova_poshta_branch")
        return body
    customer = payload.get("customer") or {}
    delivery = payload.get("delivery") or {}
    method = delivery.get("method") or "nova_poshta_branch"
    if method == "nova_poshta":
        method = "nova_poshta_branch"
    items = []
    for it in payload.get("items") or []:
        items.append({
            "product_id": it.get("product_id"),
            "product_name": it.get("product_name") or it.get("name") or "Товар",
            "size": str(it.get("size") or "—"),
            "quantity": int(it.get("quantity") or 1),
            "price": int(it.get("price") or 0),
        })
    phone = normalize_phone(customer.get("phone") or payload.get("phone") or "")
    return {
        "customer_name": customer.get("name") or payload.get("name") or "",
        "phone_number": phone,
        "email": customer.get("email") or "",
        "delivery_method": method,
        "city": delivery.get("city") or delivery.get("city_name") or "",
        "post_office": delivery.get("warehouse") or delivery.get("post_office") or "",
        "comment": payload.get("comment") or "Замовлення з чату 13pm",
        "payment_type": _order_payment_type(payload),
        "items": items,
        "nova_poshta_city_ref": delivery.get("cityRef") or delivery.get("city_ref") or "",
        "nova_poshta_warehouse_ref": delivery.get("warehouseRef") or delivery.get("warehouse_ref") or "",
    }


async def create_mono_invoice(
    *,
    amount_uah: int,
    reference: str,
    destination: str,
    items: list[dict],
    web_hook_url: str | None = None,
) -> dict:
    if not cfg.mono_token:
        return {"ok": False, "error": "MONO_TOKEN не задано"}
    basket = []
    for it in items:
        qty = int(it.get("quantity") or 1)
        price = int(it.get("price") or 0)
        basket.append({
            "name": (it.get("name") or "Товар")[:120],
            "qty": qty,
            "sum": price * 100,
            "total": price * qty * 100,
            "unit": "шт.",
            "code": str(it.get("product_id") or ""),
        })
    from .mono import invoice_id_from_url, public_webhook_url

    hook = (web_hook_url or public_webhook_url() or "").strip()
    body = {
        "amount": max(amount_uah, 1) * 100,
        "ccy": 980,
        "merchantPaymInfo": {
            "reference": reference[:40],
            "destination": destination[:280],
            "basketOrder": basket,
        },
        "redirectUrl": cfg.site_url + "/",
    }
    if hook:
        body["webHookUrl"] = hook
    async with _client() as c:
        r = await c.post(
            "https://api.monobank.ua/api/merchant/invoice/create",
            json=body,
            headers={"X-Token": cfg.mono_token},
        )
        data = r.json() if r.content else {}
        if r.status_code >= 400 or not data.get("pageUrl"):
            err = data.get("errText") or data.get("errorDescription") or r.text[:300]
            return {"ok": False, "error": err}
        inv = data.get("invoiceId") or invoice_id_from_url(data.get("pageUrl"))
        return {"ok": True, "payment_url": data["pageUrl"], "invoice_id": inv, "web_hook_url": hook or None}
