"""Розуміння вкладень: ig_post caption, Graph media, vision fallback для фото без title."""
from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from . import connection as conncfg
from . import inventory, meta
from .config import cfg

log = logging.getLogger("media_insight")

_PRODUCT_HINT = re.compile(
    r"wolfhart|вольфхарт|bravo|браво|alpha|альф\w*|delta|дельт\w*|zulu|зулу|charlie|чарлі|olive|олів|"
    r"softshell|софтшел|куртк|штани|худі|hoodie|жилет|кітель|13pm|флісов|"
    r"\d[\d\s.,]*\s*₴|\d[\d\s.,]*\s*грн",
    re.I,
)


def _has_product_signal(text: str) -> bool:
    return bool(_PRODUCT_HINT.search(text or ""))


async def _graph_media_caption(media_id: str) -> str:
    """Підтягнути caption поста за ig_post_media_id."""
    media_id = (media_id or "").strip()
    token = conncfg.page_token()
    if not media_id or not token:
        return ""
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            r = await client.get(
                f"{conncfg.graph_base()}/{media_id}",
                params={
                    "fields": "caption,username,permalink,media_type,media_url",
                    "access_token": token,
                },
            )
            data = r.json() if r.content else {}
        if r.status_code >= 400 or not isinstance(data, dict):
            log.info("graph media %s: %s", media_id, (data.get("error") or {}).get("message") if isinstance(data, dict) else r.status_code)
            return ""
        caption = (data.get("caption") or "").strip()
        return caption[:500]
    except Exception:
        log.exception("graph media caption %s", media_id)
        return ""


async def _vision_product_text(image_url: str) -> str:
    """Розпізнати модель 13pm з фото/превʼю поста (коли Meta не дала title)."""
    if not cfg.openai_api_key or not image_url.startswith("http"):
        return ""
    try:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=cfg.openai_api_key)
        resp = await client.chat.completions.create(
            model=cfg.openai_model or "gpt-4.1",
            temperature=0,
            max_tokens=120,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Це пост або фото з магазину тактичного одягу 13pm. "
                                "Витягни українською коротко: назва моделі (WOLFHART, Bravo Softshell, Alpha, Delta, Zulu, Charlie тощо), "
                                "тип (куртка/штани/худі), колір якщо є, ціну якщо видно на картинці. "
                                "Один рядок без пояснень. Якщо не впізнав товар 13pm — напиши лише: невідомо."
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                }
            ],
        )
        text = ((resp.choices[0].message.content or "") if resp.choices else "").strip()
        if not text or text.lower().startswith("невідом"):
            return ""
        return text[:240]
    except Exception:
        log.exception("vision product")
        return ""


async def enrich_inbound_text(text: str, attachments: list[dict] | None) -> str:
    """Збирає зрозумілий текст із повідомлення + пост/фото, щоб бот знав модель."""
    text = (text or "").strip()
    attachments = attachments or []
    parts: list[str] = []
    if text:
        parts.append(text)

    # 1) title/caption уже в normalize
    ctx = meta.attachment_context(attachments)
    if ctx and (not text or ctx.lower() not in text.lower()):
        parts.append(ctx)

    blob = "\n".join(parts).strip()
    if _has_product_signal(blob):
        return blob[:1200]

    # 2) ig_post_media_id → caption з Graph
    for a in attachments:
        mid = str(a.get("media_id") or a.get("ig_post_media_id") or "").strip()
        if not mid:
            continue
        caption = await _graph_media_caption(mid)
        if caption and (not blob or caption.lower() not in blob.lower()):
            parts.append(caption)
            blob = "\n".join(parts).strip()
            if _has_product_signal(blob):
                return blob[:1200]

    # 3) vision по CDN url / image
    if not _has_product_signal(blob):
        for a in attachments:
            url = (a.get("url") or "").strip()
            kind = (a.get("kind") or a.get("type") or "").lower()
            if not url.startswith("http"):
                continue
            if kind in ("image", "ig_post", "share", "ig_reel", "reel", "file", "video") or a.get("type") == "image":
                hint = await _vision_product_text(url)
                if hint:
                    parts.append(hint)
                    blob = "\n".join(parts).strip()
                    break

    return blob[:1200]


def best_catalog_match(text: str) -> dict[str, Any] | None:
    """Швидкий match у каталозі за збагаченим текстом."""
    if not (text or "").strip():
        return None
    found = inventory.resolve_products(text, limit=3)
    rows = found.get("products") or []
    return rows[0] if rows else None
