"""LP-CRM: замовлення (вхідний ключ) + каталог/залишки (вихідний ключ)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .config import cfg
from .shop import normalize_phone

log = logging.getLogger("crm")

_SIZE_TOKEN = re.compile(
    r"(?<![a-zа-яіїєґ])(4xl|3xl|2xl|xxl|xl|xs|s|m|l)(?![a-zа-яіїєґ])",
    re.I,
)
_SIZE_ORDER = ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL")
_DEMO_CATEGORY_IDS = {"1", "2", "3", "4"}  # старі демо-категорії vividmotor


def crm_base_url() -> str:
    raw = (cfg.lp_crm_api_url or "").strip()
    if raw:
        if "/api/" in raw:
            return raw.split("/api/", 1)[0].rstrip("/") + "/"
        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}/"
    return "https://vividmotor.lp-crm.biz/"


def _outgoing_key() -> str:
    return (cfg.lp_crm_outgoing_api_key or cfg.lp_crm_api_key or "").strip()


def _incoming_key() -> str:
    return (cfg.lp_crm_api_key or "").strip()


async def _post(
    path: str,
    data: dict[str, Any],
    *,
    key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict:
    token = (key or _outgoing_key()).strip()
    if not token:
        return {"ok": False, "error": "LP-CRM ключ не налаштований"}
    url = urljoin(crm_base_url(), f"api/{path.lstrip('/')}")
    form = {"key": token, **{k: str(v) for k, v in data.items() if v is not None}}
    last: dict[str, Any] = {"ok": False, "error": "немає відповіді", "url": url}

    async def _once(c: httpx.AsyncClient) -> tuple[int, Any, str]:
        r = await c.post(url, data=form)
        text = r.text or ""
        try:
            payload = r.json()
        except Exception:
            payload = {"raw": text[:2000]} if text else {}
        return r.status_code, payload, text

    for attempt in range(3):
        try:
            if client is not None:
                status_code, payload, _text = await _once(client)
            else:
                async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as c:
                    status_code, payload, _text = await _once(c)
        except httpx.HTTPError as e:
            return {"ok": False, "error": str(e), "url": url}
        if status_code == 429:
            last = {"ok": False, "error": "HTTP 429 Too Many Requests", "status_code": 429, "url": url}
            await asyncio.sleep(2.0 * (attempt + 1))
            continue
        ok = status_code < 400
        if isinstance(payload, dict):
            status = str(payload.get("status") or "").lower()
            if status in {"error", "err", "fail", "failed"}:
                ok = False
            msg = payload.get("message") or payload.get("error") or ""
            if msg and not ok:
                if isinstance(msg, list):
                    msg = "; ".join(str(x) for x in msg)
                return {
                    "ok": False,
                    "error": str(msg)[:300],
                    "status_code": status_code,
                    "url": url,
                    "payload": payload,
                }
        return {
            "ok": ok,
            "status_code": status_code,
            "url": url,
            "payload": payload,
            "error": None if ok else f"HTTP {status_code}",
        }
    return last


def _as_list(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("data", "products", "items", "result", "rows", "list"):
        raw = payload.get(key)
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)]
        if isinstance(raw, dict) and (raw.get("id") or raw.get("name") or raw.get("product_id")):
            return [raw]
        if isinstance(raw, dict):
            vals = [v for v in raw.values() if isinstance(v, dict)]
            if vals:
                return vals
    if payload.get("id") or payload.get("product_id") or payload.get("name"):
        return [payload]
    return []


def _num(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(round(float(str(val).replace(",", ".").replace(" ", ""))))
    except (TypeError, ValueError):
        return None


def _pick(raw: dict, *keys: str) -> Any:
    for k in keys:
        if k in raw and raw.get(k) not in (None, ""):
            return raw.get(k)
    low = {str(k).lower(): v for k, v in raw.items()}
    for k in keys:
        if k.lower() in low and low[k.lower()] not in (None, ""):
            return low[k.lower()]
    return None


def _extract_size_from_name(name: str) -> str | None:
    matches = _SIZE_TOKEN.findall(name or "")
    if not matches:
        return None
    from . import inventory
    return inventory.normalize_size(matches[-1])


def _base_name(name: str, size: str | None) -> str:
    n = (name or "").strip()
    if size:
        n = re.sub(rf"[\s\-_]*\b{re.escape(size)}\b", "", n, flags=re.I)
    n = re.sub(r"\s{2,}", " ", n).strip(" -–—")
    return n or (name or "Товар")


def _avail(quantity: Any, reserved: Any = None) -> int:
    q = _num(quantity)
    if q is None:
        return 0
    r = _num(reserved) or 0
    return max(0, int(q) - int(r))


def _sort_sizes(sizes: list[dict]) -> list[dict]:
    rank = {s: i for i, s in enumerate(_SIZE_ORDER)}
    return sorted(
        sizes,
        key=lambda x: rank.get(str(x.get("label") or "").upper(), 50 + len(str(x.get("label") or ""))),
    )


def _sizes_in_stock(product: dict) -> list[dict]:
    out = []
    for s in _sort_sizes(list(product.get("sizes") or [])):
        st = int(s.get("stock") or 0)
        if st > 0 and s.get("label"):
            out.append({"label": s["label"], "stock": st})
    return out


def normalize_crm_product(raw: dict, *, category_name: str = "") -> dict | None:
    """Привести запис CRM до формату локального каталогу."""
    from . import inventory

    pid = _num(_pick(raw, "product_id", "id", "productId", "goods_id"))
    name = str(_pick(raw, "name", "product_name", "title", "goods") or "").strip()
    if not pid or not name:
        return None
    price = _num(_pick(raw, "price", "cost", "sum", "product_price")) or 0
    stock = _avail(
        _pick(raw, "quantity", "remaining", "balance", "stock", "count", "qty", "ost"),
        _pick(raw, "reserved"),
    )
    size = None
    size_raw = _pick(raw, "size", "razmer", "variant", "mod")
    if size_raw:
        size = inventory.normalize_size(str(size_raw))
    if not size:
        size = _extract_size_from_name(name)

    sizes: list[dict] = []
    size_map: dict[str, int] = {}
    sub_map: dict[str, int] = {}
    variants = _pick(raw, "subs", "sizes", "variants", "offers", "modifications")
    if isinstance(variants, list):
        for v in variants:
            if not isinstance(v, dict):
                continue
            label = _pick(v, "name", "label", "size", "title")
            ns = inventory.normalize_size(str(label)) if label else None
            if not ns:
                continue
            st = _avail(
                _pick(v, "quantity", "stock", "remaining", "balance", "count"),
                _pick(v, "reserved"),
            )
            existing = next((x for x in sizes if x.get("label") == ns), None)
            if existing:
                existing["stock"] = max(int(existing.get("stock") or 0), st)
            else:
                sizes.append({"label": ns, "stock": st})
            sub_id = _num(_pick(v, "sub_id", "id"))
            if sub_id is not None:
                size_map[ns] = int(pid)
                sub_map[ns] = int(sub_id)
    if size and not sizes:
        sizes = [{"label": size, "stock": stock}]
        size_map[size] = int(pid)
    sizes = _sort_sizes(sizes)
    if sizes:
        stock = sum(int(s.get("stock") or 0) for s in sizes)

    photo = _pick(raw, "photo", "image", "img", "picture", "thumbnail")
    images = [photo] if isinstance(photo, str) and photo else []
    category = category_name or str(
        _pick(raw, "category", "category_name", "group", "section") or ""
    )
    article = str(_pick(raw, "article", "sku", "vendor_code", "code", "model") or "")
    color = str(_pick(raw, "color") or "").strip()
    old = _num(_pick(raw, "old_price", "price_old"))
    spec = _num(_pick(raw, "spec_price"))
    if spec is not None and spec > 0 and spec != price:
        old = old or spec

    return {
        "id": int(pid),
        "slug": f"crm-{pid}",
        "name": name or f"Товар {pid}",
        "price": int(price),
        "old_price": old,
        "stock": int(stock or 0),
        "in_stock": int(stock or 0) > 0,
        "category": category,
        "sizes": sizes,
        "description": str(_pick(raw, "description", "desc", "comment") or "")[:4000],
        "url": str(_pick(raw, "url", "link") or crm_base_url()),
        "images": images,
        "facts": {
            "article": article,
            "crm_product_id": int(pid),
            "crm_category_id": str(_pick(raw, "category_id") or ""),
            "source": "lp_crm",
            "size_hint": size,
            "size_map": size_map,
            "sub_map": sub_map,
            "model": str(_pick(raw, "model") or ""),
            "short": "",
            "fabric": "",
            "colors": [color] if color and color.lower() not in {"electric", "none"} else [],
            "crm_status": str(_pick(raw, "status") or ""),
        },
    }


def merge_size_variants(products: list[dict]) -> list[dict]:
    """Зібрати окремі SKU «MODEL S/M/L» в один товар. Товари з subs не чіпаємо."""
    groups: dict[str, dict] = {}
    order: list[str] = []
    for p in products:
        facts_in = dict(p.get("facts") or {})
        has_subs = bool(facts_in.get("sub_map"))
        sizes = list(p.get("sizes") or [])
        # мерджимо лише однорозмірні рядки без сітки subs
        size = None
        if not has_subs and len(sizes) <= 1:
            size = facts_in.get("size_hint") or (sizes[0].get("label") if sizes else None)
        if has_subs or not size:
            key = f"id:{p['id']}"
            item = dict(p)
            item["sizes"] = _sort_sizes(sizes)
            item["facts"] = facts_in
            groups[key] = item
            order.append(key)
            continue

        base = _base_name(p.get("name") or "", size)
        key = base.lower()
        if key not in groups:
            groups[key] = dict(p)
            groups[key]["name"] = base
            groups[key]["sizes"] = _sort_sizes(sizes)
            facts = dict(facts_in)
            facts["crm_ids"] = [p["id"]]
            facts["size_map"] = {size: p["id"]}
            # зберегти sub_map якщо був
            if facts_in.get("sub_map"):
                facts["sub_map"] = dict(facts_in["sub_map"])
            groups[key]["facts"] = facts
            order.append(key)
            continue

        g = groups[key]
        for s in sizes:
            label = s.get("label")
            if not label:
                continue
            existing = next((x for x in g["sizes"] if x.get("label") == label), None)
            if existing:
                existing["stock"] = max(int(existing.get("stock") or 0), int(s.get("stock") or 0))
            else:
                g["sizes"].append(dict(s))
        g["sizes"] = _sort_sizes(g["sizes"])
        g["stock"] = sum(int(s.get("stock") or 0) for s in g["sizes"])
        g["in_stock"] = g["stock"] > 0
        facts = g.setdefault("facts", {})
        ids = set(facts.get("crm_ids") or [g["id"]])
        ids.add(p["id"])
        facts["crm_ids"] = sorted(ids)
        facts.setdefault("size_map", {})[size] = p["id"]
        for sk, sv in (facts_in.get("sub_map") or {}).items():
            facts.setdefault("sub_map", {})[sk] = sv
    return [groups[k] for k in order]


def _walk_categories(items: list[dict] | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("id") or "").strip()
        name = str(it.get("name") or "").strip()
        if cid:
            out.append((cid, name))
        subs = it.get("subcategories")
        if isinstance(subs, list):
            out.extend(_walk_categories(subs))
    return out


async def fetch_products() -> dict:
    """Каталог LP-CRM: категорії → товари з розмірами (subs) і quantity."""
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
        cats = await _post("getCategories.html", {}, key=_outgoing_key(), client=client)
        if not cats.get("ok"):
            return {"ok": False, "error": cats.get("error") or "getCategories failed", "products": []}
        payload = cats.get("payload") if isinstance(cats.get("payload"), dict) else {}
        cat_list = payload.get("data") if isinstance(payload.get("data"), list) else []
        categories = _walk_categories(cat_list)
        if not categories:
            return {"ok": False, "error": "CRM: немає категорій", "products": []}

        # 2 паралельні запити + повтор для категорій, що впали на 429
        sem = asyncio.Semaphore(2)

        async def _cat(cid: str, cname: str) -> tuple[str, str, dict]:
            async with sem:
                res = await _post(
                    "getProductsByCategory.html",
                    {"category_id": cid},
                    key=_outgoing_key(),
                    client=client,
                )
                await asyncio.sleep(0.4)
                return cid, cname, res

        results = list(await asyncio.gather(*[_cat(cid, cname) for cid, cname in categories]))
        failed = [(cid, cname) for cid, cname, res in results if not res.get("ok")]
        if failed:
            await asyncio.sleep(2.0)
            retries = await asyncio.gather(*[_cat(cid, cname) for cid, cname in failed])
            by_id = {cid: (cname, res) for cid, cname, res in results}
            for cid, cname, res in retries:
                by_id[cid] = (cname, res)
            results = [(cid, cname, res) for cid, (cname, res) in by_id.items()]

    products: list[dict] = []
    seen: set[int] = set()
    last_err = None
    for cid, cname, res in results:
        if not res.get("ok"):
            last_err = res.get("error") or last_err
            continue
        for raw in _as_list(res.get("payload")):
            norm = normalize_crm_product(raw, category_name=cname)
            if not norm:
                continue
            status = str((norm.get("facts") or {}).get("crm_status") or "")
            cat_id = str((norm.get("facts") or {}).get("crm_category_id") or cid)
            # демо-категорії зі status=0 пропускаємо; робочий каталог — беремо
            if status == "0" and cat_id in _DEMO_CATEGORY_IDS:
                continue
            if norm["id"] in seen:
                continue
            seen.add(norm["id"])
            products.append(norm)

    if not products:
        return {"ok": False, "error": last_err or "CRM: порожній каталог", "products": []}
    merged = merge_size_variants(products)
    return {
        "ok": True,
        "products": merged,
        "raw_count": len(products),
        "endpoint": "getProductsByCategory.html",
        "categories": len(categories),
    }


async def fetch_product(product_id: int) -> dict:
    res = await _post("getProduct.html", {"product_id": int(product_id)}, key=_outgoing_key())
    if not res.get("ok"):
        return res
    payload = res.get("payload") if isinstance(res.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else None
    if not data or not data.get("id"):
        return {"ok": False, "error": "Товар не знайдено в CRM", "payload": payload}
    norm = normalize_crm_product(data)
    if not norm:
        return {"ok": False, "error": "Не вдалося розібрати товар CRM"}
    return {"ok": True, "product": norm}


async def check_stock(product_id: int, size: str | None = None, quantity: int = 1) -> dict:
    """Жива перевірка залишку в CRM; fallback — локальний каталог після sync."""
    from . import db, inventory

    quantity = max(1, int(quantity or 1))
    ns = inventory.normalize_size(size) if size else None
    live = await fetch_product(int(product_id))
    product = live.get("product") if live.get("ok") else None
    if not product:
        product = db.get_catalog_product(int(product_id))
        source = "catalog_cache"
        verified = False
        err = live.get("error")
    else:
        source = "lp_crm"
        verified = True
        err = None
    if not product:
        return {"ok": False, "error": err or "Товар не знайдено", "product_id": product_id}

    size_map = ((product.get("facts") or {}).get("size_map") or {})
    sub_map = ((product.get("facts") or {}).get("sub_map") or {})
    if ns and size_map.get(ns) and int(size_map[ns]) != int(product_id) and ns not in sub_map:
        return await check_stock(int(size_map[ns]), ns, quantity)

    avail = 0
    if ns:
        for s in product.get("sizes") or []:
            if inventory.normalize_size(str(s.get("label") or "")) == ns:
                avail = int(s.get("stock") or 0)
                break
        else:
            hint = (product.get("facts") or {}).get("size_hint")
            if hint == ns:
                avail = int(product.get("stock") or 0)
    else:
        avail = int(product.get("stock") or 0)

    can = avail >= quantity
    sizes_live = _sizes_in_stock(product)
    return {
        "ok": True,
        "stock": {
            "stockChecks": [{
                "available": avail,
                "size": ns,
                "sufficient": can,
            }]
        },
        "parsed": {
            "ok": True,
            "product_id": int(product_id),
            "name": product.get("name"),
            "size": ns,
            "available_units": avail,
            "can_order": can,
            "source": source,
            "verified": verified,
            "sizes_in_stock": sizes_live,
            "crm_sub_id": sub_map.get(ns) if ns else None,
            "say": (
                "CRM підтвердила залишок." if verified and can
                else "CRM: цього розміру немає в потрібній кількості." if verified
                else "Кеш каталогу CRM. Не гарантуй наявність без свіжого sync."
            ),
        },
        "error": err,
    }


async def probe() -> dict:
    """Діагностика ключів/ендпоінтів (для адмінки / CLI)."""
    out: dict[str, Any] = {
        "base": crm_base_url(),
        "incoming_key": bool(_incoming_key()),
        "outgoing_key": bool(_outgoing_key()),
        "endpoints": [],
    }
    checks = [
        ("getCategories.html", {}),
        ("getProductsByCategory.html", {"category_id": "7"}),
        ("getProduct.html", {"product_id": "14"}),
        ("getOrdersIdByStatus.html", {"status": "1"}),
    ]
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
        for path, data in checks:
            res = await _post(path, data, key=_outgoing_key(), client=client)
            out["endpoints"].append({
                "path": path,
                "ok": bool(res.get("ok")),
                "status_code": res.get("status_code"),
                "error": res.get("error"),
                "sample": str(res.get("payload"))[:180],
            })
            await asyncio.sleep(0.3)
    fetched = await fetch_products()
    out["catalog"] = {
        "ok": fetched.get("ok"),
        "count": len(fetched.get("products") or []),
        "error": fetched.get("error"),
        "endpoint": fetched.get("endpoint"),
    }
    return out


async def add_order(draft: dict, *, order_id: str) -> dict:
    if not cfg.lp_crm_api_url or not _incoming_key():
        return {"ok": False, "skipped": True, "error": "LP-CRM не налаштований"}
    items = draft.get("items") or []
    form: dict[str, str] = {
        "key": _incoming_key(),
        "order_id": order_id,
        "country": cfg.lp_crm_country or "UA",
        "office": cfg.lp_crm_office or "1",
        "site": cfg.lp_crm_site_host,
        "bayer_name": draft.get("name") or "",
        "phone": normalize_phone(draft.get("phone")),
        "delivery": " ".join(filter(None, [draft.get("city_name"), draft.get("warehouse_name")])),
        "comment": "13pm Meta Inbox",
    }
    for i, it in enumerate(items):
        size = it.get("size")
        local = None
        try:
            from . import db
            local = db.get_catalog_product(int(it.get("product_id"))) if it.get("product_id") else None
        except Exception:
            local = None
        crm_id = it.get("crm_product_id")
        if not crm_id and local:
            crm_id = (local.get("facts") or {}).get("crm_product_id") or local.get("id")
            size_map = (local.get("facts") or {}).get("size_map") or {}
            sub_map = (local.get("facts") or {}).get("sub_map") or {}
            if size and size_map.get(size) and size not in sub_map:
                crm_id = size_map[size]
        form[f"products[{i}][product_id]"] = str(crm_id or cfg.lp_crm_default_product_id or "1")
        form[f"products[{i}][price]"] = str(it.get("price") or 0)
        form[f"products[{i}][count]"] = str(it.get("quantity") or 1)
        form[f"products[{i}][name]"] = it.get("name") or ""
        sub_id = it.get("crm_sub_id")
        if not sub_id and local:
            sub_map = (local.get("facts") or {}).get("sub_map") or {}
            if size and sub_map.get(size):
                sub_id = sub_map[size]
        if sub_id:
            form[f"products[{i}][sub_id]"] = str(sub_id)
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(cfg.lp_crm_api_url, data=form)
            text = (r.text or "")[:800]
    except httpx.HTTPError as e:
        return {"ok": False, "error": str(e)}
    # Порожня 200 — не успіх. JSON status=error / «дубль» розбираємо окремо.
    if not (text or "").strip():
        log.info("LP-CRM empty body status=%s", r.status_code)
        return {"ok": False, "status": r.status_code, "error": "порожня відповідь CRM", "body": text}
    data = None
    try:
        data = json.loads(text)
    except Exception:
        data = None
    if isinstance(data, dict):
        status = str(data.get("status") or "").lower()
        msg = data.get("message")
        if isinstance(msg, list):
            msg_l = " ".join(str(x) for x in msg).lower()
        else:
            msg_l = str(msg or "").lower()
        # Дубль телефону/замовлення = уже в CRM
        if "дубл" in msg_l or "duplicate" in msg_l:
            crm_id = data.get("order_id") or data.get("id") or data.get("crm_id")
            return {
                "ok": True,
                "duplicate": True,
                "status": r.status_code,
                "crm_id": str(crm_id) if crm_id else None,
                "body": text,
            }
        if status in ("error", "err", "fail", "failed") or data.get("error"):
            log.info("LP-CRM: %s %s", r.status_code, text[:200])
            return {"ok": False, "status": r.status_code, "error": msg or data.get("error") or text[:200], "body": text}
        crm_id = data.get("order_id") or data.get("id") or data.get("crm_id")
        return {
            "ok": True,
            "status": r.status_code,
            "crm_id": str(crm_id) if crm_id else None,
            "body": text,
            "raw": data,
        }
    ok = r.status_code < 400 and "error" not in text.lower()[:120]
    if not ok:
        log.info("LP-CRM: %s %s", r.status_code, text[:200])
    return {"ok": ok, "status": r.status_code, "body": text}
