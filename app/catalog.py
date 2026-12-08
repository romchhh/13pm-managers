"""Синк каталогу 13pm у SQLite і пошук по RAG-чанках."""
from __future__ import annotations

import logging
import math
import re

from . import db, inventory, shop
from .config import cfg

log = logging.getLogger("catalog")


def _sizes(raw: dict) -> list[dict]:
    variants = raw.get("size_variants") or (raw.get("variants") or {}).get("size_variants") or raw.get("sizes") or []
    out = []
    for v in variants:
        if isinstance(v, dict):
            out.append({
                "label": v.get("label") or v.get("size") or v.get("name") or "",
                "stock": v.get("stock"),
            })
        elif v:
            out.append({"label": str(v), "stock": None})
    return out


def _products_from_feed(payload) -> list[dict]:
    if isinstance(payload, dict):
        items = payload.get("products") or payload.get("items") or payload.get("data") or []
    else:
        items = payload or []
    products = []
    for raw in items:
        if not isinstance(raw, dict) or raw.get("id") is None:
            continue
        pid = int(raw["id"])
        slug = raw.get("slug") or ""
        pricing = raw.get("pricing") or {}
        availability = raw.get("availability") or {}
        taxonomy = raw.get("taxonomy") or {}
        content = raw.get("content_plain") or raw.get("content") or {}
        if not isinstance(content, dict):
            content = {}
        urls = raw.get("urls") or {}
        flags = raw.get("flags") or {}
        variants = raw.get("variants") or {}
        price = raw.get("price") if raw.get("price") is not None else pricing.get("price")
        old = raw.get("old_price") if raw.get("old_price") is not None else pricing.get("old_price")
        stock = raw.get("stock") if raw.get("stock") is not None else availability.get("stock_units")
        in_stock = raw.get("in_stock") if "in_stock" in raw else availability.get("in_stock", (stock or 0) > 0)
        cats = taxonomy.get("categories") or []
        category = raw.get("category_name") or (cats[0].get("name") if cats else "") or ""
        short = (content.get("short_description") or "").strip()
        desc = (content.get("description") or raw.get("description") or "").strip()
        fabric = (content.get("fabric_composition") or "").strip()
        lining = (content.get("lining_description") or "").strip()
        colors = []
        color_uk = {
            "black": "чорний",
            "blue": "синій",
            "olive": "олива",
            "navy": "темно-синій",
            "white": "білий",
            "grey": "сірий",
            "gray": "сірий",
            "khaki": "хакі",
            "coyote": "койот",
        }
        for color in variants.get("colors") or []:
            if isinstance(color, dict) and color.get("name"):
                name = str(color["name"])
                colors.append(name)
                uk = color_uk.get(name.lower())
                if uk and uk not in colors:
                    colors.append(uk)
        description = " ".join(part for part in (short, desc, fabric, lining) if part)
        url = urls.get("product") or shop.product_url(slug, pid)
        images = _image_urls(raw)
        products.append({
            "id": pid,
            "slug": slug,
            "name": raw.get("name") or f"Товар {pid}",
            "price": int(price or 0),
            "old_price": int(old) if old else None,
            "stock": int(stock or 0),
            "in_stock": bool(in_stock),
            "category": category,
            "sizes": _sizes(raw),
            "description": description[:4000],
            "url": url,
            "images": images,
            "facts": {
                "article": raw.get("article") or "",
                "summary": (raw.get("summary") or "")[:500],
                "short": short[:500],
                "fabric": fabric,
                "lining": lining,
                "colors": colors,
                "discount_percentage": pricing.get("discount_percentage"),
                "free_delivery": bool(flags.get("free_delivery_badge")),
                "is_hit": bool(flags.get("is_hit")),
                "is_new": bool(flags.get("is_new")),
            },
        })
    return products


def _image_urls(raw: dict) -> list[str]:
    media = raw.get("media") or {}
    items = media.get("items") if isinstance(media, dict) else media
    found: list[str] = []
    if isinstance(items, list):
        for it in items:
            url = it.get("url") if isinstance(it, dict) else (it if isinstance(it, str) else "")
            if url:
                found.append(url)
    for key in ("image", "image_url", "photo", "cover"):
        val = raw.get(key)
        if isinstance(val, str) and val:
            found.append(val)
    out: list[str] = []
    seen = set()
    for url in found:
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
        if len(out) >= 8:
            break
    return out


def _chunk(text: str, size: int = 900) -> list[str]:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    parts = []
    while text:
        parts.append(text[:size])
        text = text[size:]
    return parts


async def _embed(texts: list[str]) -> list[list[float] | None]:
    if not texts:
        return []
    if not cfg.openai_api_key:
        return [None] * len(texts)
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=cfg.openai_api_key)
    out: list[list[float] | None] = []
    for i in range(0, len(texts), 64):
        batch = texts[i:i + 64]
        try:
            resp = await client.embeddings.create(model=cfg.openai_embed_model, input=batch)
            vectors = [None] * len(batch)
            for item in resp.data:
                vectors[item.index] = item.embedding
            out.extend(vectors)
        except Exception:
            log.exception("embeddings batch failed")
            out.extend([None] * len(batch))
    return out


async def _store_chunks(source: str, chunks: list[dict]) -> None:
    old = {c["ref"]: c for c in db.list_chunks() if c["source"] == source}
    pending = []
    for ch in chunks:
        prev = old.get(str(ch["ref"]))
        if prev and prev.get("text") == ch["text"] and prev.get("embedding"):
            ch["embedding"] = prev["embedding"]
        else:
            pending.append(ch)
    vectors = await _embed([c["text"] for c in pending])
    for ch, vec in zip(pending, vectors):
        ch["embedding"] = vec
    db.replace_chunks(source, chunks)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0 or nb == 0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


async def sync_catalog() -> dict:
    """Підтягує каталог з LP-CRM (або фід сайту) + сторінки політики."""
    products: list[dict] = []
    source = (cfg.catalog_source or "crm").lower()
    used_source = None
    crm_error = None
    if source in ("crm", "lp_crm", "lp-crm", "auto"):
        try:
            from . import crm
            crm_res = await crm.fetch_products()
            if crm_res.get("ok") and crm_res.get("products"):
                products = crm_res["products"]
                used_source = "lp_crm"
                log.info(
                    "catalog sync from LP-CRM: %s products via %s",
                    len(products), crm_res.get("endpoint"),
                )
            else:
                crm_error = crm_res.get("error") or "CRM порожня"
                log.warning("LP-CRM catalog: %s", crm_error)
        except Exception as e:
            crm_error = str(e)
            log.exception("LP-CRM catalog")
    if not products and source in ("site", "feed", "auto", "crm", "lp_crm", "lp-crm"):
        # fallback на сайт, якщо CRM недоступна (або джерело = site)
        if source == "site" or source == "feed" or crm_error:
            try:
                feed = await shop.fetch_catalog_feed()
                products = _products_from_feed(feed)
                if products:
                    used_source = "site"
                    log.info("catalog sync from site feed: %s products", len(products))
            except Exception as e:
                log.exception("catalog feed")
                if not products:
                    db.set_catalog_sync(
                        ok=False,
                        error=str(e) if not crm_error else f"CRM: {crm_error}; site: {e}",
                        source="site",
                    )
                    return {"ok": False, "error": str(e)}
    if not products:
        err = crm_error or "Порожній каталог"
        db.set_catalog_sync(products=0, chunks=0, ok=False, error=err, source=used_source or source)
        return {"ok": False, "error": err, "products": 0}
    db.replace_catalog(products)
    product_chunks = []
    for p in products:
        sizes = ", ".join(
            f"{s['label']} ({s['stock']})" if s.get("stock") is not None else s["label"]
            for s in (p.get("sizes") or []) if s.get("label")
        )
        facts = p.get("facts") or {}
        colors = ", ".join(facts.get("colors") or []) or "—"
        text = (
            f"id {p['id']}. {p['name']}. Категорія: {p.get('category') or '—'}. "
            f"Ціна: {p['price']} грн. "
            f"{'Стара ціна: ' + str(p['old_price']) + ' грн. ' if p.get('old_price') else ''}"
            f"Кольори: {colors}. Тканина: {facts.get('fabric') or '—'}. "
            f"Наявність: {'так' if p['in_stock'] else 'ні'}, залишок {p['stock']}. "
            f"Розміри: {sizes or 'без розмірної сітки'}. "
            f"Фото: {len(p.get('images') or [])} шт, показувати через send_product_photos, не посиланням. "
            f"{facts.get('short') or ''} {p.get('description') or ''}"
        )
        for i, part in enumerate(_chunk(text)):
            product_chunks.append({"ref": f"{p['id']}:{i}", "text": part})
    await _store_chunks("product", product_chunks)

    info_chunks = []
    try:
        store = await shop.fetch_store()
        info_chunks.append({
            "ref": "store",
            "text": "Це офіційний магазин тактичного одягу 13pm tactic (13pm.com.ua). " + str(store)[:3500],
        })
        pages = []
        legal = ((store.get("legal") or {}).get("links") or [])
        site_pages = (store.get("pages") or {})
        for link in legal:
            if link.get("href"):
                pages.append(link["href"])
        for href in site_pages.values():
            if isinstance(href, str):
                pages.append(href)
        seen = set()
        for href in pages:
            path = href.replace(cfg.site_url, "") or "/"
            if path in seen or not path.startswith("/"):
                continue
            seen.add(path)
            text = await shop.fetch_page_text(path)
            if text:
                for i, part in enumerate(_chunk(text, 1200)):
                    info_chunks.append({"ref": f"{path}:{i}", "text": part})
    except Exception:
        log.exception("store pages")
    if info_chunks:
        await _store_chunks("site", info_chunks)
    from . import knowledge
    kb = await knowledge.refresh_from_site()
    kb_chunks = [
        {"ref": article["id"], "text": f"{article['title']}. {article['body']}"}
        for article in knowledge.articles()
    ]
    await _store_chunks("knowledge", kb_chunks)
    chunk_total = len(product_chunks) + len(info_chunks) + len(kb_chunks)
    db.set_catalog_sync(
        products=len(products),
        chunks=chunk_total,
        ok=True,
        error=None,
        source=used_source or source,
    )
    log.info(
        "Каталог: %s товарів (%s), %s product chunks, %s site chunks, knowledge %s",
        len(products), used_source or source, len(product_chunks), len(info_chunks), kb.get("updated"),
    )
    return {
        "ok": True,
        "products": len(products),
        "chunks": chunk_total,
        "source": used_source or source,
        "knowledge": kb,
        "synced_at": db.catalog_sync_status().get("synced_at"),
    }


async def search(query: str, limit: int = 6) -> list[dict]:
    """Семантичний пошук, якщо є ембеддинги, інакше текстовий збіг по каталогу."""
    q = (query or "").strip()
    if not q:
        return []
    chunks = db.list_chunks(embedded_only=True)
    hits: list[dict] = []
    if chunks and cfg.openai_api_key:
        vecs = await _embed([q])
        qv = vecs[0] if vecs else None
        if qv:
            ranked = []
            for c in chunks:
                ranked.append((_cosine(qv, c["embedding"]), c))
            ranked.sort(key=lambda x: -x[0])
            for score, c in ranked[:limit]:
                if score < 0.25:
                    continue
                hit = {"score": round(score, 3), "source": c["source"], "text": c["text"]}
                if c["source"] == "product":
                    pid = inventory.product_id_from_chunk_ref(c.get("ref") or "")
                    if pid:
                        hit["product_id"] = pid
                        card = db.get_catalog_product(pid)
                        if card:
                            hit["sizes_in_stock"] = [
                                f"{s['size']} ({s['units']} шт)"
                                for s in inventory.enrich_product_card(card)["sizes_in_stock"]
                            ]
                hits.append(hit)
    if hits:
        return hits
    from . import knowledge
    articles = knowledge.search(q, 2)
    policy = [{
        "score": 1,
        "source": "knowledge",
        "text": f"{article['title']}. {article['body'][:700]}",
    } for article in articles]
    products = db.search_catalog_text(q, limit)
    product_hits = [{
        "score": 1,
        "source": "product",
        "text": (
            f"{p['name']} — {p['price']} грн, "
            f"{'в наявності' if p['in_stock'] else 'немає'} ({p['stock']} шт). "
            f"Тканина: {(p.get('facts') or {}).get('fabric') or '—'}. "
            f"{(p.get('description') or '')[:280]}"
        ),
        "product_id": p["id"],
        "sizes_in_stock": [
            f"{s['size']} ({s['units']} шт)"
            for s in inventory.enrich_product_card(p)["sizes_in_stock"]
        ],
    } for p in products]
    return policy + product_hits
