"""Робота з Meta: перевірка підпису, розбір вебхуків, відправка повідомлень, профіль користувача."""
import hashlib
import hmac
import json
import logging
import time
import uuid

import httpx

from . import connection as conncfg

log = logging.getLogger("meta")
_client: httpx.AsyncClient | None = None

DAY = 24 * 3600
WEEK = 7 * DAY


class MetaError(Exception):
    pass


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        # ліміти вище — щоб sync аватарів не блокував відправку
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0),
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
        )
    return _client


# user_id -> unix ts до якого не повторювати fetch_profile (consent #230 тощо)
_profile_skip_until: dict[str, float] = {}
_PROFILE_SKIP_TTL = 6 * 3600


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _graph() -> str:
    return conncfg.graph_base()


# ---------- вебхуки ----------

def verify_signature(raw_body: bytes, header: str | None) -> bool:
    secret = conncfg.app_secret()
    if not header or not header.startswith("sha256=") or not secret:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


def _normalize_attachments(raw: list | None) -> list[dict]:
    """Зберігає title/url/media_id з ig_post/share — без цього бот «не бачить» картку товару."""
    out = []
    for a in raw or []:
        if not isinstance(a, dict):
            continue
        typ = (a.get("type") or "file").lower()
        payload = a.get("payload") if isinstance(a.get("payload"), dict) else {}
        url = (
            payload.get("url")
            or payload.get("fallback_url")
            or payload.get("target_url")
            or payload.get("media_url")
            or a.get("url")
        )
        title = (
            payload.get("title")
            or payload.get("name")
            or payload.get("caption")
            or a.get("title")
            or a.get("name")
            or ""
        )
        media_id = (
            payload.get("ig_post_media_id")
            or payload.get("media_id")
            or payload.get("reel_video_id")
            or a.get("ig_post_media_id")
            or ""
        )
        # Instagram / Messenger generic template / product share
        elements = payload.get("elements") if isinstance(payload.get("elements"), list) else []
        for el in elements[:3]:
            if not isinstance(el, dict):
                continue
            if not title:
                title = (el.get("title") or el.get("name") or "").strip()
            if not url:
                url = (
                    el.get("image_url")
                    or el.get("url")
                    or (el.get("default_action") or {}).get("url")
                )
            if el.get("subtitle") and title and el.get("subtitle") not in title:
                title = f"{title} {el.get('subtitle')}"
        product = payload.get("product") if isinstance(payload.get("product"), dict) else {}
        if product:
            title = title or (product.get("name") or product.get("title") or "")
            url = url or product.get("url") or product.get("link") or product.get("image_url")
        if typ == "fallback" and not url and not title and not media_id:
            continue
        # UI: ig_post/share з превʼю → image; інакше video/audio/file
        if typ in ("image", "ig_post", "share", "template") and url:
            store_type = "image"
        elif typ in ("video", "ig_reel", "reel") and url:
            store_type = "video"
        elif typ in ("audio", "file", "image", "video"):
            store_type = typ
        else:
            store_type = "file"
        item = {
            "type": store_type,
            "kind": typ,
        }
        if url:
            item["url"] = url
        if title:
            item["name"] = str(title).strip()[:400]
        if media_id:
            item["media_id"] = str(media_id).strip()
        if payload.get("price") is not None:
            item["price"] = payload.get("price")
        out.append(item)
    return out


def attachment_context(attachments: list | None) -> str:
    """Текст із метаданих вкладень (назва товару з реклами/share), без vision."""
    parts: list[str] = []
    for a in attachments or []:
        if not isinstance(a, dict):
            continue
        name = (a.get("name") or a.get("title") or "").strip()
        url = (a.get("url") or "").strip()
        kind = (a.get("kind") or a.get("type") or "").lower()
        if name:
            parts.append(name)
        # site product links інколи в url
        if url and ("13pm" in url.lower() or "product" in url.lower() or "catalog" in url.lower()):
            parts.append(url)
        # позначка типу — щоб у blob був сигнал «пост»
        if kind in ("ig_post", "share", "ig_reel", "reel", "template") and name:
            pass  # name уже достатньо
    # унікальні підряд
    out: list[str] = []
    for p in parts:
        if p and (not out or out[-1] != p):
            out.append(p)
    return "\n".join(out)[:800]


def parse_webhook(payload: dict) -> list[dict]:
    """Приводить payload Messenger / Instagram до єдиного списку подій."""
    channel = {"page": "facebook", "instagram": "instagram"}.get(payload.get("object"))
    if not channel:
        return []
    events = []
    for entry in payload.get("entry", []):
        for m in entry.get("messaging", []):
            sender = (m.get("sender") or {}).get("id")
            recipient = (m.get("recipient") or {}).get("id")
            ts = int((m.get("timestamp") or time.time() * 1000) / 1000)
            customer = recipient if (m.get("message") or {}).get("is_echo") else sender

            # delivery / seen receipts
            if m.get("delivery"):
                d = m["delivery"]
                events.append({
                    "type": "delivery",
                    "channel": channel,
                    "customer_id": sender or recipient,
                    "mids": d.get("mids") or [],
                    "watermark": int(d["watermark"]) if d.get("watermark") else None,
                    "ts": ts,
                })
                continue
            if m.get("read"):
                r = m["read"]
                events.append({
                    "type": "read",
                    "channel": channel,
                    "customer_id": sender or recipient,
                    "mids": [r["mid"]] if r.get("mid") else [],
                    "watermark": int(r["watermark"]) if r.get("watermark") else None,
                    "ts": ts,
                })
                continue

            msg, postback, referral = m.get("message"), m.get("postback"), m.get("referral")
            if msg:
                if msg.get("is_deleted"):
                    continue
                is_echo = bool(msg.get("is_echo"))
                text = msg.get("text") or ""
                # Quick reply: текст кнопки + payload (PAY_FULL / ORDER_CONFIRM_YES тощо)
                qr = msg.get("quick_reply") or {}
                if isinstance(qr, dict) and qr.get("payload"):
                    qr_payload = str(qr["payload"]).strip()
                    if qr_payload and qr_payload not in text:
                        text = f"{text} {qr_payload}".strip() if text else qr_payload
                attachments = _normalize_attachments(msg.get("attachments"))
                # Картка товару з ads/share часто без тексту — підтягуємо title в text
                att_ctx = attachment_context(attachments)
                if att_ctx:
                    if not text:
                        text = att_ctx
                    elif att_ctx.lower() not in text.lower():
                        text = f"{text}\n{att_ctx}".strip()
                # Реклама / icebreaker: ads_context_data інколи несе назву товару
                ref = msg.get("referral") if isinstance(msg.get("referral"), dict) else None
                if ref:
                    ads = ref.get("ads_context_data") if isinstance(ref.get("ads_context_data"), dict) else {}
                    ad_title = (ads.get("ad_title") or ads.get("post_id") or ref.get("ref") or "").strip()
                    if ad_title and ad_title.lower() not in text.lower():
                        text = f"{text}\n{ad_title}".strip() if text else ad_title
                if not text and not attachments:
                    continue
                events.append({
                    "type": "message",
                    "channel": channel,
                    "customer_id": recipient if is_echo else sender,
                    "is_echo": is_echo,
                    "text": text,
                    "attachments": attachments,
                    "mid": msg.get("mid"),
                    "ts": ts,
                })
            elif postback:
                title = (postback.get("title") or "").strip()
                pb_payload = (postback.get("payload") or "").strip()
                text = " ".join(x for x in (title, pb_payload) if x).strip()
                if text and sender:
                    events.append({
                        "type": "message",
                        "channel": channel, "customer_id": sender, "is_echo": False,
                        "text": text, "attachments": [], "mid": postback.get("mid"), "ts": ts,
                    })
            elif referral and isinstance(referral, dict) and sender:
                ads = referral.get("ads_context_data") if isinstance(referral.get("ads_context_data"), dict) else {}
                bits = [
                    (referral.get("ref") or "").strip(),
                    (ads.get("ad_title") or "").strip(),
                    (referral.get("type") or "").strip(),
                ]
                text = " ".join(x for x in bits if x).strip()
                if text:
                    events.append({
                        "type": "message",
                        "channel": channel, "customer_id": sender, "is_echo": False,
                        "text": text, "attachments": [], "mid": None, "ts": ts,
                    })
    return [e for e in events if e.get("customer_id")]


# ---------- відправка ----------

def window_status(last_user_ts: int | None) -> str:
    """'open' (до 24 год), 'human_agent' (до 7 днів, якщо дозволено), 'closed'."""
    if not last_user_ts:
        return "closed"
    age = time.time() - last_user_ts
    if age <= DAY:
        return "open"
    if conncfg.human_agent_tag() and age <= WEEK:
        return "human_agent"
    return "closed"


def split_text(text: str, limit: int, by_bytes: bool = False) -> list[str]:
    size = (lambda s: len(s.encode("utf-8"))) if by_bytes else len
    text = text.strip()
    parts: list[str] = []
    while text:
        if size(text) <= limit:
            parts.append(text)
            break
        lo, hi = 1, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if size(text[:mid]) <= limit:
                lo = mid
            else:
                hi = mid - 1
        cut = lo
        head = text[:cut]
        br = max(head.rfind("\n"), head.rfind(" "))
        if br > cut * 0.5:
            cut = br
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    return parts


def _actor_id(channel: str) -> str:
    """Куди POST /messages і /message_attachments.

    Page Access Token: завжди /me — Graph підставляє сторінку з токена.
    Так не ловимо (#100) Page ID in request does not match page ID in access token,
    коли в БД лишився старий page_id після зміни сторінки.

    IG_ID — лише fallback без page-токена (System User).
    """
    m = conncfg.get_meta()
    page_id = (m.get("page_id") or "").strip()
    ig_id = (m.get("ig_id") or "").strip()
    if conncfg.page_token():
        if channel == "instagram" and not page_id and ig_id:
            return ig_id
        if channel == "facebook" and not page_id and not ig_id:
            # все одно пробуємо me — токен сам визначить сторінку
            pass
        return "me"
    if channel == "instagram":
        if page_id:
            return page_id
        if ig_id:
            return ig_id
        raise MetaError("Instagram не підключений — перевір статус у вкладці Підключення")
    if not page_id:
        raise MetaError("Facebook Page не підключена — перевір статус у вкладці Підключення")
    return page_id


def _require_send_window(last_user_ts: int | None) -> str:
    state = window_status(last_user_ts)
    if state == "closed":
        raise MetaError(
            "Вікно відповіді закрите: з останнього повідомлення клієнта минуло понад 24 години "
            "(7 днів із Human Agent). Дочекайтесь нового повідомлення від клієнта."
        )
    return state


async def _heal_page_id_from_token(token: str) -> str | None:
    """Підтягує page_id з /me токена, якщо в БД застарів."""
    try:
        r = await client().get(
            f"{_graph()}/me",
            params={"fields": "id,name", "access_token": token},
        )
        data = r.json() if r.content else {}
        pid = str((data or {}).get("id") or "").strip()
        if r.status_code >= 400 or not pid:
            return None
        name = (data.get("name") or "").strip()
        conncfg.save_meta({"page_id": pid, "page_name": name or conncfg.get_meta().get("page_name") or ""})
        log.info("Meta page_id healed from token /me: %s (%s)", pid, name)
        return pid
    except Exception:
        log.exception("heal page_id")
        return None


async def _post_message(channel: str, recipient_id: str, message: dict, state: str) -> str | None:
    token = conncfg.page_token()
    if not token:
        raise MetaError("PAGE_ACCESS_TOKEN порожній — підключи сторінку в адмінці")
    actor_id = _actor_id(channel)
    payload: dict = {"recipient": {"id": recipient_id}, "message": message}
    if state == "open":
        payload["messaging_type"] = "RESPONSE"
    else:
        payload["messaging_type"] = "MESSAGE_TAG"
        payload["tag"] = "HUMAN_AGENT"

    async def _do(actor: str):
        return await client().post(
            f"{_graph()}/{actor}/messages", json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )

    try:
        r = await _do(actor_id)
    except httpx.HTTPError as e:
        raise MetaError(f"Мережева помилка: {e}") from e
    try:
        data = r.json()
    except ValueError:
        data = {}
    err = data.get("error", {}) if isinstance(data, dict) else {}
    err_msg = str(err.get("message") or "")
    if (
        (r.status_code >= 400 or err)
        and "page id in request does not match" in err_msg.lower()
        and actor_id != "me"
    ):
        await _heal_page_id_from_token(token)
        try:
            r = await _do("me")
            data = r.json() if r.content else {}
            err = data.get("error", {}) if isinstance(data, dict) else {}
        except Exception:
            log.exception("retry /me after page_id mismatch")
    if r.status_code >= 400 or (isinstance(data, dict) and "error" in data):
        err = data.get("error", {}) if isinstance(data, dict) else {}
        raise MetaError(f"Meta API: ({err.get('code', r.status_code)}) {err.get('message', r.text[:200])}")
    return data.get("message_id") or data.get("id")


# Messenger приймає емодзі. Instagram у документації — лише слово love.
_REACTION_EMOJI = {
    "love": "❤️",
    "like": "👍",
    "haha": "😂",
    "wow": "😮",
    "sad": "😢",
    "angry": "😠",
}


async def send_reaction(channel: str, recipient_id: str, message_id: str, reaction: str | None = "love") -> str | None:
    """Ставить реакцію на повідомлення. Порожня реакція знімає її. Повертає ключ реакції."""
    token = conncfg.page_token()
    if not token or not message_id or not recipient_id:
        raise MetaError("Немає токена або id повідомлення для реакції")
    reaction = (reaction or "").strip()
    if reaction and reaction not in _REACTION_EMOJI:
        reaction = "love"
    if channel == "instagram" and reaction and reaction != "love":
        reaction = "love"
    actor_id = _actor_id(channel)
    if reaction:
        sent = "love" if channel == "instagram" else _REACTION_EMOJI[reaction]
        payload = {
            "recipient": {"id": recipient_id},
            "sender_action": "react",
            "payload": {"message_id": message_id, "reaction": sent},
        }
    else:
        payload = {
            "recipient": {"id": recipient_id},
            "sender_action": "unreact",
            "payload": {"message_id": message_id},
        }
    try:
        r = await client().post(
            f"{_graph()}/{actor_id}/messages",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as e:
        raise MetaError(f"Мережева помилка: {e}") from e
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400 or "error" in data:
        err = data.get("error", {})
        raise MetaError(f"Meta API: ({err.get('code', r.status_code)}) {err.get('message', r.text[:200])}")
    return reaction or None


async def send_text(channel: str, recipient_id: str, text: str, last_user_ts: int | None) -> str | None:
    """Відправляє текст користувачу. Повертає message_id останньої частини."""
    return await send_rich_message(
        channel, recipient_id, text, last_user_ts=last_user_ts,
    )


async def send_rich_message(
    channel: str,
    recipient_id: str,
    text: str,
    *,
    buttons: list[dict] | None = None,
    quick_replies: list[dict] | None = None,
    last_user_ts: int | None,
) -> str | None:
    """Текст + кнопки (template) та/або quick replies."""
    from .messaging import clip_title, normalize_buttons, normalize_quick_replies

    state = _require_send_window(last_user_ts)
    if conncfg.dry_run():
        log.info("[DRY_RUN] %s -> %s rich: %s btns=%s qr=%s", channel, recipient_id, text, buttons, quick_replies)
        return f"dry_{uuid.uuid4().hex[:12]}"

    btns = normalize_buttons(buttons)
    qr = normalize_quick_replies(quick_replies)
    last_mid = None
    body_text = (text or "").strip()

    if btns:
        tmpl_limit = 640 if channel == "facebook" else 1000
        tmpl_text = (body_text[:tmpl_limit] if body_text else "Обери дію 👇").strip() or "Обери дію 👇"
        meta_btns = []
        for b in btns:
            if b["type"] == "web_url":
                meta_btns.append({
                    "type": "web_url",
                    "url": b["url"],
                    "title": clip_title(b.get("title"), "Відкрити"),
                })
            elif b["type"] == "postback":
                meta_btns.append({
                    "type": "postback",
                    "title": clip_title(b.get("title"), "ОК"),
                    "payload": (b.get("payload") or "OK")[:900],
                })
        msg = {
            "attachment": {
                "type": "template",
                "payload": {
                    "template_type": "button",
                    "text": tmpl_text,
                    "buttons": meta_btns[:3],
                },
            },
        }
        last_mid = await _post_message(channel, recipient_id, msg, state)
        # Друге повідомлення збиває кнопки/QR у чаті — після template більше нічого не шлемо.
        return last_mid

    if qr or body_text:
        limit, by_bytes = (900, True) if channel == "instagram" else (2000, False)
        parts = split_text(body_text, limit, by_bytes) if body_text else [""]
        for i, part in enumerate(parts):
            msg: dict = {"text": part or "Обери варіант 👇"}
            if i == len(parts) - 1 and qr:
                msg["quick_replies"] = [
                    {
                        "content_type": "text",
                        "title": q["title"],
                        "payload": q["payload"],
                    }
                    for q in qr
                ]
            last_mid = await _post_message(channel, recipient_id, msg, state)
    return last_mid


def guess_attachment_type(filename: str, content_type: str | None = None) -> str:
    ct = (content_type or "").lower()
    name = (filename or "").lower()
    if ct.startswith("image/") or name.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
        return "image"
    if ct.startswith("video/") or name.endswith((".mp4", ".mov", ".m4v")):
        return "video"
    if ct.startswith("audio/") or name.endswith((".mp3", ".ogg", ".wav", ".m4a")):
        return "audio"
    return "file"


async def upload_attachment(channel: str, file_bytes: bytes, filename: str, content_type: str | None) -> tuple[str, str]:
    """Завантажує файл у Meta. Повертає (attachment_id, type)."""
    if conncfg.dry_run():
        return f"dry_att_{uuid.uuid4().hex[:10]}", guess_attachment_type(filename, content_type)
    token = conncfg.page_token()
    if not token:
        raise MetaError("PAGE_ACCESS_TOKEN порожній")
    actor_id = _actor_id(channel)
    att_type = guess_attachment_type(filename, content_type)
    mime = content_type or "application/octet-stream"
    try:
        r = await client().post(
            f"{_graph()}/{actor_id}/message_attachments",
            data={
                "message": json_dumps_attachment(att_type),
                "access_token": token,
            },
            files={"filedata": (filename or "file", file_bytes, mime)},
            timeout=httpx.Timeout(90.0, connect=10.0),
        )
    except httpx.HTTPError as e:
        raise MetaError(f"Мережева помилка upload: {e}") from e
    data = r.json() if r.content else {}
    if r.status_code >= 400 or "error" in data or not data.get("attachment_id"):
        err = (data.get("error") or {}).get("message") or r.text[:200]
        raise MetaError(f"Upload: {err}")
    return str(data["attachment_id"]), att_type


def json_dumps_attachment(att_type: str) -> str:
    return json.dumps({"attachment": {"type": att_type, "payload": {"is_reusable": True}}})


def _image_to_jpeg(content: bytes, ctype: str) -> tuple[bytes, str, str]:
    """Meta стабільніше їсть JPEG, ніж webp — конвертуємо коли можна."""
    ctype = (ctype or "image/jpeg").split(";")[0].strip().lower()
    if ctype in {"image/jpeg", "image/jpg"}:
        return content, "image/jpeg", ".jpg"
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(content))
        if im.mode in ("RGBA", "P", "LA"):
            im = im.convert("RGB")
        elif im.mode != "RGB":
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), "image/jpeg", ".jpg"
    except Exception:
        ext = {"image/webp": ".webp", "image/png": ".png", "image/gif": ".gif"}.get(ctype, ".jpg")
        return content, ctype if ctype.startswith("image/") else "image/jpeg", ext


async def send_remote_image(channel: str, recipient_id: str, image_url: str, last_user_ts: int | None) -> str | None:
    """Завантажує фото з сайту і надсилає його файлом, не посиланням."""
    try:
        r = await client().get(
            image_url,
            follow_redirects=True,
            headers={"Accept": "image/*,*/*", "User-Agent": "13pm-inbox/1.0"},
            timeout=httpx.Timeout(45.0, connect=10.0),
        )
    except httpx.HTTPError as e:
        raise MetaError(f"Фото не завантажилось: {e}") from e
    if r.status_code >= 400 or not r.content:
        raise MetaError(f"Фото не завантажилось ({r.status_code})")
    if len(r.content) > 8 * 1024 * 1024:
        raise MetaError("Фото завелике")
    ctype = (r.headers.get("content-type") or "image/jpeg").split(";")[0].strip().lower()
    data, ctype, ext = _image_to_jpeg(r.content, ctype)
    att_id, att_type = await upload_attachment(channel, data, f"photo{ext}", ctype)
    mid = await send_attachment(channel, recipient_id, att_id, att_type, last_user_ts)
    if not mid:
        raise MetaError("Meta не повернула message_id для фото")
    return mid


async def send_attachment(channel: str, recipient_id: str, attachment_id: str, att_type: str,
                          last_user_ts: int | None) -> str | None:
    state = _require_send_window(last_user_ts)
    if conncfg.dry_run():
        log.info("[DRY_RUN] %s attachment %s -> %s", channel, att_type, recipient_id)
        return f"dry_{uuid.uuid4().hex[:12]}"
    return await _post_message(
        channel, recipient_id,
        {"attachment": {"type": att_type, "payload": {"attachment_id": attachment_id}}},
        state,
    )


async def fetch_profile(channel: str, user_id: str) -> dict:
    """Ім'я / username / фото (best effort). Для IG поле profile_pic доступне після діалогу."""
    if conncfg.dry_run():
        return {}
    uid = str(user_id)
    skip_until = _profile_skip_until.get(uid, 0)
    if skip_until > time.time():
        return {}
    token = conncfg.page_token()
    if not token:
        return {}
    fields = "name,username,profile_pic" if channel == "instagram" else "name,profile_pic"
    try:
        r = await client().get(
            f"{_graph()}/{uid}",
            params={"fields": fields, "access_token": token},
            timeout=httpx.Timeout(6.0, connect=4.0),
        )
        if r.status_code == 200:
            data = r.json()
            pic = data.get("profile_pic") or data.get("profile_picture_url")
            _profile_skip_until.pop(uid, None)
            return {
                "name": data.get("name"),
                "username": data.get("username"),
                "avatar_url": pic,
            }
        # #230 consent тощо — не долбимо API хвилинами
        try:
            code = (r.json().get("error") or {}).get("code")
        except ValueError:
            code = None
        if code in (230, 10, 100, 190) or r.status_code in (400, 403, 401):
            _profile_skip_until[uid] = time.time() + _PROFILE_SKIP_TTL
        log.info("Профіль %s недоступний: %s", uid, r.text[:200])
    except httpx.HTTPError as e:
        _profile_skip_until[uid] = time.time() + 600
        log.info("Профіль %s: мережева помилка %s", uid, e)
    return {}


def _parse_iso_ts(value: str | None) -> int:
    if not value:
        return int(time.time())
    try:
        # 2026-11-26T12:47:07+0000
        from datetime import datetime
        cleaned = value.replace("+0000", "+00:00")
        return int(datetime.fromisoformat(cleaned).timestamp())
    except ValueError:
        return int(time.time())


async def sync_instagram(limit: int = 40, messages_per_thread: int = 30, fetch_avatars: int = 3) -> dict:
    """Підтягує розмови/повідомлення з Instagram Conversations API у локальну БД."""
    import asyncio
    from . import db  # локальний імпорт, щоб уникнути циклів

    m = conncfg.get_meta()
    ig_id = m.get("ig_id") or ""
    token = conncfg.page_token()
    if not ig_id or not token:
        return {"ok": False, "error": "Instagram не підключений", "conversations": 0, "messages": 0}

    fields = (
        f"id,updated_time,participants,"
        f"messages.limit({messages_per_thread}){{id,created_time,from,to,message,attachments}}"
    )
    try:
        r = await client().get(
            f"{_graph()}/{ig_id}/conversations",
            params={
                "platform": "instagram",
                "fields": fields,
                "limit": limit,
                "access_token": token,
            },
            timeout=httpx.Timeout(30.0, connect=8.0),
        )
        data = r.json() if r.content else {}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"Мережева помилка: {e}", "conversations": 0, "messages": 0}
    if r.status_code >= 400 or "error" in data:
        err = (data.get("error") or {}).get("message") or r.text[:200]
        return {"ok": False, "error": err, "conversations": 0, "messages": 0}

    threads = data.get("data") or []
    conv_n = msg_n = avatar_n = 0
    need_avatar: list[dict] = []
    now_ts = time.time()
    for thread in threads:
        parts = ((thread.get("participants") or {}).get("data") or [])
        customer = next((p for p in parts if str(p.get("id")) != str(ig_id)), None)
        if not customer or not customer.get("id"):
            continue
        external_id = str(customer["id"])
        conv, created = db.upsert_conversation("instagram", external_id)
        conv_n += 1
        db.update_profile(
            conv["id"],
            customer.get("name"),
            customer.get("username"),
            None,
        )
        skip = _profile_skip_until.get(external_id, 0) > now_ts
        if (
            fetch_avatars > 0
            and not skip
            and (created or not conv.get("avatar_url"))
            and len(need_avatar) < fetch_avatars
        ):
            need_avatar.append(conv)

        raw_msgs = ((thread.get("messages") or {}).get("data") or [])
        # API повертає від нових до старих — сортуємо за часом зростання
        parsed = []
        for raw in raw_msgs:
            text = (raw.get("message") or "").strip()
            if not text and raw.get("attachments"):
                text = "[вкладення]"
            if not text:
                continue
            from_id = str(((raw.get("from") or {}).get("id") or ""))
            ts = _parse_iso_ts(raw.get("created_time"))
            mid = raw.get("id")
            if from_id == str(ig_id):
                direction, sender = "out", "page"
            else:
                direction, sender = "in", "user"
            parsed.append((ts, direction, sender, text, mid))
        parsed.sort(key=lambda x: x[0])

        # історія з API — без unread; живі повідомлення прийдуть вебхуком
        for ts, direction, sender, text, mid in parsed:
            added = db.add_message(
                conv["id"], direction, sender, text, mid=mid, ts=ts, bump_unread=False,
            )
            if added:
                msg_n += 1

    async def _one_avatar(conv: dict) -> bool:
        fresh = db.get_conversation(conv["id"]) or conv
        prof = await fetch_profile("instagram", fresh["external_id"])
        if prof.get("avatar_url") or prof.get("name"):
            db.update_profile(
                fresh["id"],
                prof.get("name"),
                prof.get("username"),
                prof.get("avatar_url"),
            )
            return bool(prof.get("avatar_url"))
        return False

    if need_avatar:
        results = await asyncio.gather(*(_one_avatar(c) for c in need_avatar), return_exceptions=True)
        avatar_n = sum(1 for r in results if r is True)

    repaired = db.repair_conversation_previews()
    return {
        "ok": True,
        "conversations": conv_n,
        "messages": msg_n,
        "avatars": avatar_n,
        "threads": len(threads),
        "repaired_previews": repaired,
    }


# без conversations — воно вимагає pages_manage_metadata
_MESSAGING_FIELDS = (
    "messages,messaging_postbacks,message_echoes,"
    "message_deliveries,message_reads,messaging_referrals"
)


async def ensure_app_webhook_subscriptions(callback_url: str | None = None) -> dict:
    """На рівні App підписує object=page / instagram на messaging-поля (інакше Meta не шле вебхуки)."""
    m = conncfg.get_meta()
    app_id = (m.get("app_id") or "").strip()
    secret = (m.get("app_secret") or "").strip()
    verify = (m.get("verify_token") or "").strip()
    if not app_id or not secret or not verify:
        return {"ok": False, "error": "Потрібні APP_ID, APP_SECRET і VERIFY_TOKEN"}
    if not callback_url:
        return {"ok": False, "error": "Немає callback_url (ngrok / публічний HTTPS)"}
    app_token = f"{app_id}|{secret}"
    results: dict = {"ok": True, "callback_url": callback_url}
    specs = {
        "page": _MESSAGING_FIELDS,
        "instagram": "messages,messaging_seen,messaging_postbacks,message_reactions,message_edit",
    }
    try:
        for obj, fields in specs.items():
            r = await client().post(
                f"{_graph()}/{app_id}/subscriptions",
                data={
                    "object": obj,
                    "callback_url": callback_url,
                    "fields": fields,
                    "include_values": "true",
                    "verify_token": verify,
                    "access_token": app_token,
                },
            )
            data = r.json() if r.content else {}
            if r.status_code >= 400 or data.get("success") is False:
                err = (data.get("error") or {}).get("message") or r.text[:200]
                results[obj] = {"ok": False, "error": err}
                results["ok"] = False
            else:
                results[obj] = {"ok": True}
    except httpx.HTTPError as e:
        return {"ok": False, "error": str(e)}
    return results


async def ensure_facebook_webhook_subscription() -> dict:
    """Підписує Page на Messenger webhooks (messages / deliveries / reads)."""
    m = conncfg.get_meta()
    page_id = m.get("page_id") or ""
    token = conncfg.page_token()
    if not page_id or not token:
        return {"ok": False, "error": "Facebook Page не підключена"}
    try:
        r = await client().post(
            f"{_graph()}/{page_id}/subscribed_apps",
            params={"subscribed_fields": _MESSAGING_FIELDS, "access_token": token},
        )
        data = r.json() if r.content else {}
        if r.status_code >= 400 or data.get("success") is False:
            err = (data.get("error") or {}).get("message") or r.text[:200]
            return {"ok": False, "error": err}
        return {"ok": True, "page_id": page_id}
    except httpx.HTTPError as e:
        return {"ok": False, "error": str(e)}


async def ensure_instagram_webhook_subscription() -> dict:
    """Підписує застосунок на messages для IG-акаунта (якщо є права)."""
    m = conncfg.get_meta()
    ig_id = m.get("ig_id") or ""
    token = conncfg.page_token()
    if not ig_id or not token:
        return {"ok": False, "error": "Instagram не підключений"}
    try:
        r = await client().post(
            f"{_graph()}/{ig_id}/subscribed_apps",
            params={
                "subscribed_fields": "messages,messaging_postbacks,messaging_seen,message_reactions,message_edit",
                "access_token": token,
            },
        )
        data = r.json() if r.content else {}
        if r.status_code >= 400 or data.get("success") is False:
            err = (data.get("error") or {}).get("message") or r.text[:200]
            return {"ok": False, "error": err}
        return {"ok": True}
    except httpx.HTTPError as e:
        return {"ok": False, "error": str(e)}


async def sync_facebook(limit: int = 40, messages_per_thread: int = 30, fetch_avatars: int = 3) -> dict:
    """Підтягує Messenger-розмови з Page Conversations API."""
    import asyncio
    from . import db

    m = conncfg.get_meta()
    page_id = m.get("page_id") or ""
    token = conncfg.page_token()
    if not page_id or not token:
        return {"ok": False, "error": "Facebook Page не підключена", "conversations": 0, "messages": 0}

    fields = (
        f"id,updated_time,participants,"
        f"messages.limit({messages_per_thread}){{id,created_time,from,to,message,attachments}}"
    )
    try:
        r = await client().get(
            f"{_graph()}/{page_id}/conversations",
            params={
                "platform": "messenger",
                "fields": fields,
                "limit": limit,
                "access_token": token,
            },
            timeout=httpx.Timeout(30.0, connect=8.0),
        )
        data = r.json() if r.content else {}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"Мережева помилка: {e}", "conversations": 0, "messages": 0}
    if r.status_code >= 400 or "error" in data:
        err = (data.get("error") or {}).get("message") or r.text[:200]
        return {"ok": False, "error": err, "conversations": 0, "messages": 0}

    threads = data.get("data") or []
    conv_n = msg_n = avatar_n = 0
    need_avatar: list[dict] = []
    now_ts = time.time()
    for thread in threads:
        parts = ((thread.get("participants") or {}).get("data") or [])
        customer = next((p for p in parts if str(p.get("id")) != str(page_id)), None)
        if not customer or not customer.get("id"):
            continue
        external_id = str(customer["id"])
        conv, created = db.upsert_conversation("facebook", external_id)
        conv_n += 1
        db.update_profile(conv["id"], customer.get("name"), customer.get("username") or customer.get("email"), None)
        skip = _profile_skip_until.get(external_id, 0) > now_ts
        if (
            fetch_avatars > 0
            and not skip
            and (created or not conv.get("avatar_url"))
            and len(need_avatar) < fetch_avatars
        ):
            need_avatar.append(conv)

        raw_msgs = ((thread.get("messages") or {}).get("data") or [])
        parsed = []
        for raw in raw_msgs:
            text = (raw.get("message") or "").strip()
            if not text and raw.get("attachments"):
                text = "[вкладення]"
            if not text:
                continue
            from_id = str(((raw.get("from") or {}).get("id") or ""))
            ts = _parse_iso_ts(raw.get("created_time"))
            mid = raw.get("id")
            if from_id == str(page_id):
                direction, sender = "out", "page"
            else:
                direction, sender = "in", "user"
            parsed.append((ts, direction, sender, text, mid))
        parsed.sort(key=lambda x: x[0])
        for ts, direction, sender, text, mid in parsed:
            added = db.add_message(
                conv["id"], direction, sender, text, mid=mid, ts=ts, bump_unread=False,
            )
            if added:
                msg_n += 1

    async def _one_avatar(conv: dict) -> bool:
        fresh = db.get_conversation(conv["id"]) or conv
        prof = await fetch_profile("facebook", fresh["external_id"])
        if prof.get("avatar_url") or prof.get("name"):
            db.update_profile(
                fresh["id"], prof.get("name"), prof.get("username"), prof.get("avatar_url"),
            )
            return bool(prof.get("avatar_url"))
        return False

    if need_avatar:
        results = await asyncio.gather(*(_one_avatar(c) for c in need_avatar), return_exceptions=True)
        avatar_n = sum(1 for x in results if x is True)

    repaired = db.repair_conversation_previews()
    return {
        "ok": True,
        "conversations": conv_n,
        "messages": msg_n,
        "avatars": avatar_n,
        "threads": len(threads),
        "repaired_previews": repaired,
    }
