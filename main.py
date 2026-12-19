"""FastAPI: вебхуки Meta (Messenger + Instagram), API адмін-панелі, SSE для живих оновлень."""
import asyncio
import hashlib
import hmac
import html
import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import connection as conncfg
from app import catalog, db, meta
from app.agents import AGENTS
from app.config import cfg

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # щоб токени не потрапляли в логи
log = logging.getLogger("app")

STATIC_DIR = Path(__file__).resolve().parent / "static"
MEDIA_DIR = Path(__file__).resolve().parent / "data" / "media"
SESSION_TTL = 7 * 24 * 3600
COOKIE = "session"
MEDIA_DIR.mkdir(parents=True, exist_ok=True)


# ---------- події в реальному часі (SSE) ----------

class Hub:
    def __init__(self) -> None:
        self.queues: set[asyncio.Queue] = set()

    def publish(self, event: dict) -> None:
        for q in list(self.queues):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass


hub = Hub()


async def _sync_loop() -> None:
    """Періодично підтягує Messenger + Instagram (на випадок пропущених вебхуків)."""
    while True:
        try:
            m = conncfg.get_meta()
            if not conncfg.page_token():
                await asyncio.sleep(60)
                continue
            changed = False
            if m.get("page_id"):
                fb = await meta.sync_facebook(fetch_avatars=0)
                if fb.get("ok") and (fb.get("messages") or 0) > 0:
                    log.info("FB sync: +%s msg у %s розмовах", fb.get("messages"), fb.get("conversations"))
                    changed = True
            if m.get("ig_id"):
                ig = await meta.sync_instagram(fetch_avatars=0)
                if ig.get("ok") and (ig.get("messages") or 0) > 0:
                    log.info("IG sync: +%s msg у %s розмовах", ig.get("messages"), ig.get("conversations"))
                    changed = True
            if changed:
                hub.publish({"type": "sync"})
        except Exception:
            log.exception("sync loop")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(_: FastAPI):
    cfg.validate()
    db.init_db()
    from app.agent import set_notify

    def _agent_notify(cid, **extra):
        payload = {
            "type": extra.pop("type", "message"),
            "conversation_id": cid,
            "direction": extra.pop("direction", "out"),
        }
        payload.update(extra)
        hub.publish(payload)

    set_notify(_agent_notify)
    m = conncfg.get_meta()
    log.info("Старт. DRY_RUN=%s, Graph API %s, token=%s",
             m["dry_run"], m["graph_version"], "yes" if m["page_access_token"] else "no")
    async def _bootstrap():
        if not conncfg.page_token():
            return
        try:
            status = await conncfg.probe_status()
            log.info("Meta probe on start: fb=%s ig=%s",
                     status.get("facebook", {}).get("active"),
                     status.get("instagram", {}).get("active"))
        except Exception:
            log.exception("Meta probe on start failed")
        m = conncfg.get_meta()
        # App-level Page/IG fields (messages!) — інакше Meta шле все крім листування
        try:
            cb = await _public_webhook_url()
            app_sub = await meta.ensure_app_webhook_subscriptions(cb)
            log.info("App webhook subscriptions: %s", app_sub)
        except Exception:
            log.exception("App webhook subscriptions failed")
        if m.get("page_id"):
            sub_fb = await meta.ensure_facebook_webhook_subscription()
            log.info("FB webhook subscribe: %s", sub_fb)
            try:
                synced_fb = await meta.sync_facebook(fetch_avatars=3)
                log.info("FB initial sync: %s", synced_fb)
                if synced_fb.get("ok"):
                    hub.publish({"type": "sync"})
            except Exception:
                log.exception("FB initial sync failed")
        if m.get("ig_id"):
            sub = await meta.ensure_instagram_webhook_subscription()
            log.info("IG webhook subscribe: %s", sub)
            try:
                synced = await meta.sync_instagram()
                log.info("IG initial sync: %s", synced)
                if synced.get("ok"):
                    hub.publish({"type": "sync"})
            except Exception:
                log.exception("IG initial sync failed")

    async def _catalog_loop():
        """Оновлення фіда за CATALOG_SYNC_HOURS (дефолт 4 год), одразу якщо каталог застарів."""
        await asyncio.sleep(3)
        while True:
            try:
                hours = getattr(cfg, "catalog_sync_hours", 24)
                if db.catalog_is_stale(hours):
                    result = await catalog.sync_catalog()
                    log.info("Catalog daily sync: %s", result)
                    wait = max(3600, hours * 3600)
                else:
                    status = db.catalog_sync_status()
                    age = int(time.time()) - int(status.get("synced_at") or 0)
                    wait = max(300, hours * 3600 - age)
                    log.info(
                        "Catalog fresh (%s товарів, вік %.1f год), наступне оновлення через %.1f год",
                        status.get("catalog_count") or status.get("products"),
                        age / 3600,
                        wait / 3600,
                    )
            except Exception as e:
                log.exception("catalog sync")
                db.set_catalog_sync(ok=False, error=str(e), touch_time=False)
                wait = 3600
            await asyncio.sleep(wait)

    async def _assist_loop():
        """Бекап тиші менеджера + follow-up клієнту через ~30 хв."""
        await asyncio.sleep(20)
        while True:
            try:
                settings = db.get_settings()
                if settings.get("auto_reply_enabled", True):
                    from app import assist
                    from app.agent import _send_customer_message

                    for hit in assist.list_assist_candidates():
                        await run_silence_takeover(hit)

                    for hit in assist.list_bot_unanswered_candidates():
                        conv = hit["conv"]
                        cid = conv["id"]
                        if not assist.claim(cid):
                            continue
                        try:
                            assist.mark_assisted(cid, hit.get("inbound_mid"))
                            log.info("Bot unanswered catch-up → conv=%s", cid)
                            await auto_reply(conv, hit["text"], settings)
                        except Exception:
                            log.exception("bot unanswered catch-up conv=%s", cid)
                        finally:
                            assist.release(cid)

                    for hit in assist.list_followup_candidates():
                        conv = hit["conv"]
                        try:
                            sent = await _send_customer_message(
                                conv, assist.followup_text(), drop_on_fail=True,
                            )
                            if sent.get("ok"):
                                assist.mark_followup_sent(conv["id"])
                                hub.publish({
                                    "type": "message",
                                    "direction": "out",
                                    "conversation_id": conv["id"],
                                })
                                log.info("Follow-up 30хв → conv=%s", conv.get("id"))
                            else:
                                # Meta (#10) / вікно / токен — не спамимо і не лишаємо failed у чаті
                                assist.mark_followup_blocked(
                                    conv["id"], sent.get("error") or "send_failed",
                                )
                                hub.publish({
                                    "type": "conversation",
                                    "conversation_id": conv["id"],
                                })
                                log.warning(
                                    "Follow-up skipped conv=%s: %s",
                                    conv.get("id"), (sent.get("error") or "")[:180],
                                )
                        except Exception:
                            log.exception("followup conv=%s", conv.get("id"))
            except Exception:
                log.exception("assist loop")
            from app import assist as assist_mod
            await asyncio.sleep(assist_mod.ASSIST_POLL_SEC)

    async def _bot_schedule_loop():
        from app import bot_schedule

        def _on_change(settings: dict) -> None:
            hub.publish({
                "type": "bot_power",
                "auto_reply_enabled": bool(settings.get("auto_reply_enabled")),
                "night_schedule_enabled": bool(settings.get("night_schedule_enabled", True)),
            })

        await bot_schedule.schedule_loop(on_change=_on_change)

    boot_task = asyncio.create_task(_bootstrap())
    sync_task = asyncio.create_task(_sync_loop())
    catalog_task = asyncio.create_task(_catalog_loop())
    assist_task = asyncio.create_task(_assist_loop())
    bot_sched_task = asyncio.create_task(_bot_schedule_loop())
    yield
    boot_task.cancel()
    assist_task.cancel()
    sync_task.cancel()
    catalog_task.cancel()
    bot_sched_task.cancel()
    await meta.close()


app = FastAPI(title="13pm Inbox", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/media", StaticFiles(directory=str(MEDIA_DIR)), name="media")


# ---------- авторизація адмінки ----------

def _sign(value: str) -> str:
    return hmac.new(cfg.session_secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def make_session() -> str:
    exp = str(int(time.time()) + SESSION_TTL)
    return f"{exp}.{_sign(exp)}"


def session_ok(token: str) -> bool:
    try:
        exp, sig = token.split(".", 1)
        return hmac.compare_digest(sig, _sign(exp)) and int(exp) > time.time()
    except ValueError:
        return False


def require_auth(request: Request) -> None:
    if not session_ok(request.cookies.get(COOKIE, "")):
        raise HTTPException(401, "Unauthorized")


_login_fails: dict[str, list[float]] = {}


class LoginBody(BaseModel):
    username: str
    password: str


def _creds_ok(username: str, password: str) -> bool:
    """Порівняння логіна/пароля без раннього виходу (менше витоку через таймінг)."""
    u = username.strip().encode()
    p = password.encode()
    eu = cfg.admin_username.encode()
    ep = cfg.admin_password.encode()
    user_ok = hmac.compare_digest(u, eu) if len(u) == len(eu) else False
    pass_ok = hmac.compare_digest(p, ep) if len(p) == len(ep) else False
    return user_ok and pass_ok


@app.post("/api/login")
async def login(body: LoginBody, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    recent = [t for t in _login_fails.get(ip, []) if t > time.time() - 300]
    if len(recent) >= 5:
        raise HTTPException(429, "Забагато спроб. Спробуйте за кілька хвилин.")
    if not _creds_ok(body.username, body.password):
        recent.append(time.time())
        _login_fails[ip] = recent
        raise HTTPException(401, "Невірний логін або пароль")
    _login_fails.pop(ip, None)
    response.set_cookie(COOKIE, make_session(), max_age=SESSION_TTL, httponly=True,
                        samesite="lax", secure=cfg.cookie_secure)
    return {"ok": True}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
async def me(_: None = Depends(require_auth)):
    return {"ok": True, "dry_run": conncfg.dry_run()}


# ---------- вебхуки Meta ----------

@app.get("/webhook")
async def webhook_verify(request: Request):
    p = request.query_params
    expected = conncfg.verify_token().encode()
    got = p.get("hub.verify_token", "").encode()
    if p.get("hub.mode") == "subscribe" and expected and hmac.compare_digest(got, expected):
        return PlainTextResponse(p.get("hub.challenge", ""))
    raise HTTPException(403, "Verification failed")


@app.post("/webhook")
async def webhook_receive(request: Request, background: BackgroundTasks):
    raw = await request.body()
    if not conncfg.skip_signature_check() and not meta.verify_signature(raw, request.headers.get("X-Hub-Signature-256")):
        log.warning("Вебхук з невірним підписом відхилено (перевір APP_SECRET)")
        raise HTTPException(403, "Invalid signature")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "Bad JSON")
    for ev in meta.parse_webhook(payload):
        background.add_task(handle_event, ev)
    return {"status": "ok"}  # Meta чекає швидку відповідь 200


@app.post("/webhook/mono")
async def webhook_mono(request: Request, background: BackgroundTasks):
    """Monobank acquiring: success → НП + CRM + повідомлення клієнту."""
    from app import mono as mono_wh

    raw = await request.body()
    x_sign = request.headers.get("x-sign") or request.headers.get("X-Sign")
    if not await mono_wh.verify_signature(raw, x_sign):
        log.warning("Mono webhook: невірний x-sign")
        raise HTTPException(403, "Invalid mono signature")
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        raise HTTPException(400, "Bad JSON")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Bad payload")
    background.add_task(_handle_mono_webhook, payload)
    return {"status": "ok"}


async def _handle_mono_webhook(payload: dict) -> None:
    from app import mono as mono_wh

    try:
        result = await mono_wh.handle_invoice_status(payload)
        log.info(
            "Mono webhook: status=%s invoice=%s result=%s",
            payload.get("status"),
            payload.get("invoiceId"),
            {k: result.get(k) for k in ("ok", "already", "ignored", "conversation_id", "ttn", "notified", "error")},
        )
        if result.get("conversation_id") and result.get("notified"):
            hub.publish({
                "type": "message",
                "direction": "out",
                "conversation_id": result["conversation_id"],
            })
    except Exception:
        log.exception("Mono webhook handler")


async def run_silence_takeover(hit: dict) -> None:
    """Human мовчить ≥1 хв → mode=bot + відповідь (таймер або бекап-цикл)."""
    from app import assist

    conv = hit["conv"]
    cid = conv["id"]
    if not assist.claim(cid):
        return
    try:
        again = assist.evaluate_takeover(cid)
        if not again:
            return
        settings = db.get_settings()
        if not settings.get("auto_reply_enabled", True):
            return
        conv = assist.takeover_to_bot(cid)
        assist.mark_assisted(cid, again.get("inbound_mid"))
        hub.publish({
            "type": "conversation",
            "conversation_id": conv["id"],
            "mode": "bot",
        })
        log.info("Assist 1хв → mode=bot + reply conv=%s", conv.get("id"))
        await auto_reply(conv, again["text"], settings)
    except Exception:
        log.exception("silence takeover conv=%s", cid)
    finally:
        assist.release(cid)


async def handle_event(ev: dict) -> None:
    try:
        et = ev.get("type") or "message"
        if et in ("delivery", "read"):
            await handle_receipt(ev)
            return
        if ev.get("is_echo"):
            await handle_echo(ev)
            return
        conv, created = db.upsert_conversation(ev["channel"], ev["customer_id"])
        msg = db.add_message(
            conv["id"], "in", "user", ev.get("text") or "",
            mid=ev.get("mid"), ts=ev.get("ts"),
            attachments=ev.get("attachments") or [],
        )
        if msg is None:
            return  # дубль доставки
        fresh = db.get_conversation(conv["id"]) or conv
        preview = (ev.get("text") or "").strip()
        if not preview and ev.get("attachments"):
            preview = "[вкладення]"
        hub.publish({
            "type": "message",
            "direction": "in",
            "conversation_id": fresh["id"],
            "channel": fresh.get("channel") or ev["channel"],
            "is_new": created,
            "title": fresh.get("username") or fresh.get("name") or fresh.get("external_id") or "Клієнт",
            "preview": (preview or "Нове повідомлення")[:160],
            "unread": fresh.get("unread") or 1,
        })

        if created or not conv.get("name") or not conv.get("avatar_url"):
            asyncio.create_task(refresh_profile(conv))

        settings = db.get_settings()
        fresh = db.get_conversation(conv["id"]) or conv
        inbound_text = (ev.get("text") or "").strip()
        from app import assist, automation
        from app import sizing as sizing_mod

        assist_ok = False
        if fresh.get("mode") != "bot":
            # Чати, які авто-FAQ з реклами помилково кинув у human — повертаємо бота.
            recent = db.list_messages(fresh["id"], limit=10)
            page_faq = any(
                m.get("direction") == "out"
                and (m.get("sender") or "") == "page"
                and automation.is_automated_page_echo(m.get("text") or "")
                for m in recent
            )
            looks_like_measures = bool(sizing_mod.parse_measurements(inbound_text).get("complete")) or (
                automation.recently_asked_measurements(recent)
                and bool(re.search(r"\d", inbound_text))
                and len(inbound_text) <= 48
            )
            resume_bot = page_faq and (
                automation.is_size_icebreaker(inbound_text) or looks_like_measures
            )
            if resume_bot:
                assist.cancel_timer(fresh["id"])
                db.set_mode(fresh["id"], "bot")
                fresh = db.get_conversation(fresh["id"]) or fresh
                log.info("Повернули mode=bot після рекламного FAQ conv=%s", fresh["id"])
            else:
                db.flag_needs_human(fresh["id"])
                hub.publish({"type": "conversation", "conversation_id": fresh["id"]})
                # Дані замовлення / заміри — одразу; інакше точний таймер 1 хв
                assist_ok = assist.should_assist_now(fresh, inbound_text, recent)
                if assist_ok:
                    fresh = assist.takeover_to_bot(fresh["id"])
                    assist.mark_assisted(fresh["id"], ev.get("mid"))
                    hub.publish({
                        "type": "conversation",
                        "conversation_id": fresh["id"],
                        "mode": "bot",
                    })
                    log.info("Assist → mode=bot + reply conv=%s", fresh["id"])
                else:
                    assist.schedule_human_assist(fresh["id"], run_silence_takeover)
                    log.info(
                        "Авто відповідь відкладена: mode=%s conv=%s (таймер %sс)",
                        fresh.get("mode"), fresh.get("id"), assist.MANAGER_SILENT_SEC,
                    )
        else:
            assist.cancel_timer(fresh["id"])
        from app import media_insight
        atts = ev.get("attachments") or []
        reply_text = inbound_text
        if atts:
            # title → Graph caption → vision: щоб бот розумів пост/фото товару
            try:
                enriched = await media_insight.enrich_inbound_text(inbound_text, atts)
                if enriched and enriched != inbound_text:
                    reply_text = enriched
                    if msg.get("id"):
                        db.patch_message_text(msg["id"], enriched, conv_id=fresh["id"])
                elif enriched:
                    reply_text = enriched
            except Exception:
                log.exception("media enrich conv=%s", fresh.get("id"))
        if not reply_text and (fresh.get("mode") == "bot" or assist_ok) and atts:
            # Якщо Meta Ads уже назвала модель у привітанні — не питай «яка модель».
            from app import automation, style as style_mod
            draft = db.get_draft(fresh["id"])
            recent = db.list_messages(fresh["id"], limit=8)
            known = bool(draft.get("interest_product_id") or draft.get("interest_product_name"))
            if not known:
                for m in reversed(recent):
                    body = (m.get("text") or "")
                    if m.get("direction") == "out" and automation.is_automated_page_echo(body):
                        automation.absorb_page_echo(fresh["id"], body)
                        draft = db.get_draft(fresh["id"])
                        known = bool(draft.get("interest_product_id") or draft.get("interest_product_name"))
                        if known:
                            break
            if known:
                # Ведемо як share з відомою моделлю
                name = draft.get("interest_product_name") or "модель"
                reply_text = f"{name}\nклієнт надіслав фото/пост"
            elif automation.should_skip_duplicate_cta(fresh["id"], "бачу вкладення напишіть текстом"):
                reply_text = ""
            else:
                clarify = style_mod.PHRASES.get("attachment_clarify") or (
                    "Бачу вкладення 👌 Напишіть текстом модель або зріст і вагу."
                )
                try:
                    if settings.get("auto_reply_enabled", True):
                        from app.agent import _send_customer_message
                        await _send_customer_message(fresh, clarify)
                        reply_text = ""
                except Exception:
                    log.exception("attachment clarify")
                    reply_text = "клієнт надіслав фото/вкладення"
        if not settings["auto_reply_enabled"]:
            log.info("Авто відповідь вимкнена в налаштуваннях")
        elif reply_text and (fresh.get("mode") == "bot" or assist_ok):
            from app import debounce

            async def _run(merged: str, _conv=fresh, _settings=settings):
                await auto_reply(_conv, merged, _settings)

            await debounce.schedule(fresh["id"], reply_text, _run)
    except Exception:
        log.exception("Помилка обробки події %s", ev)


async def handle_receipt(ev: dict) -> None:
    conv, _ = db.upsert_conversation(ev["channel"], ev["customer_id"])
    status = "delivered" if ev.get("type") == "delivery" else "seen"
    n = db.mark_outbound_status(
        conv["id"], mids=ev.get("mids") or None, watermark=ev.get("watermark"), status=status,
    )
    if n:
        hub.publish({"type": "message", "conversation_id": conv["id"]})


async def handle_echo(ev: dict) -> None:
    """Повідомлення від імені сторінки (Page Inbox або авто-FAQ/icebreaker з реклами)."""
    from app import assist, automation

    conv, _ = db.upsert_conversation(ev["channel"], ev["customer_id"])
    if ev.get("mid") and db.attach_echo(conv["id"], ev["mid"], ev.get("text") or ""):
        return
    text = ev.get("text") or ""
    msg = db.add_message(
        conv["id"], "out", "page", text,
        mid=ev.get("mid"), ts=ev.get("ts"),
        attachments=ev.get("attachments") or [],
        status="sent",
    )
    if msg:
        atts = ev.get("attachments") or []
        from app import debounce, draft_ops
        # ТТН — human + прапорці відправки. «Вибачте, це бот» — лише human, без блоку продажів.
        if automation.is_shipment_message(text, atts):
            assist.cancel_timer(conv["id"])
            debounce.cancel(conv["id"])
            db.set_mode(conv["id"], "human")
            db.clear_needs_human(conv["id"])
            try:
                automation.mark_shipment_handled(conv["id"], text=text)
            except Exception:
                log.exception("mark shipment")
            log.info("Echo ТТН/відправка → mode=human conv=%s", conv["id"])
        elif automation.is_live_manager_echo(text) or draft_ops.is_manager_order_lock(text):
            # «🟩 Продажи / штани ALPHA» тощо — менеджер уже в чаті, бот мовчить
            assist.cancel_timer(conv["id"])
            debounce.cancel(conv["id"])
            db.set_mode(conv["id"], "human")
            db.clear_needs_human(conv["id"])
            try:
                automation.absorb_page_echo(conv["id"], text)
            except Exception:
                log.exception("absorb manager product echo")
            log.info("Echo менеджер/продажі → mode=human conv=%s text=%s", conv["id"], (text or "")[:80])
        # Авто Meta Ads — лишаємо mode=bot, але скасовуємо відкладену відповідь (антидубль).
        elif automation.is_automated_page_echo(text):
            assist.cancel_timer(conv["id"])
            debounce.cancel(conv["id"])
            if (db.get_conversation(conv["id"]) or {}).get("mode") != "bot":
                db.set_mode(conv["id"], "bot")
            try:
                automation.absorb_page_echo(conv["id"], text)
            except Exception:
                log.exception("absorb page echo")
            log.info("Echo авто-FAQ — mode=bot, debounce cancelled conv=%s", conv["id"])
        else:
            # Реальна відповідь менеджера з Meta Inbox — бот мовчить
            assist.cancel_timer(conv["id"])
            debounce.cancel(conv["id"])
            db.set_mode(conv["id"], "human")
            db.clear_needs_human(conv["id"])
            try:
                automation.absorb_page_echo(conv["id"], text)
            except Exception:
                log.exception("absorb page echo")
            log.info("Echo менеджера → mode=human conv=%s text=%s", conv["id"], (text or "")[:80])
        hub.publish({"type": "message", "conversation_id": conv["id"]})


async def refresh_profile(conv: dict) -> None:
    prof = await meta.fetch_profile(conv["channel"], conv["external_id"])
    if prof:
        db.update_profile(
            conv["id"],
            prof.get("name"),
            prof.get("username"),
            prof.get("avatar_url"),
        )
        hub.publish({"type": "conversation", "conversation_id": conv["id"]})


async def auto_reply(conv: dict, text: str, settings: dict) -> None:
    # Після затримки 5–10с — свіжий стан чату / вікно Meta
    from app import automation

    db.refresh_last_user_message_at(conv["id"])
    conv = db.get_conversation(conv["id"]) or conv
    if (conv.get("mode") or "bot") != "bot":
        log.info("auto_reply skip: mode=%s conv=%s", conv.get("mode"), conv.get("id"))
        return
    if meta.window_status(conv.get("last_user_message_at")) == "closed":
        log.info("auto_reply skip: window closed conv=%s", conv.get("id"))
        return
    history = db.list_messages(conv["id"], limit=40)
    # Менеджер / сторінка вже відповіли після inbound — не дублюємо
    if automation.page_or_manager_replied_after_inbound(history):
        log.info("auto_reply skip: page/manager already replied conv=%s", conv.get("id"))
        return
    reply = None
    if settings.get("ai_manager_enabled", True) and cfg.openai_api_key:
        try:
            from app.agent import reply as ai_reply
            inbound_mid = next(
                (m.get("mid") for m in reversed(history) if m.get("direction") == "in" and m.get("mid")),
                None,
            )
            reply = await ai_reply(conv, text, history, inbound_mid=inbound_mid)
        except Exception:
            log.exception("AI-менеджер не відповів, фолбек на правила")
            reply = None
    handled = isinstance(reply, dict) and reply.get("handled")
    if handled:
        reply = None
    elif not reply:
        agent = AGENTS[conv["channel"]]
        reply = await agent.reply(
            text, settings["channels"][conv["channel"]], conv=conv,
            is_first=db.count_out(conv["id"]) == 0, last_bot_ts=db.last_bot_ts(conv["id"]), history=history,
        )
    if reply:
        from app import guardrails, messaging
        plain = reply if isinstance(reply, str) else (reply.get("text") or "")
        plain = guardrails.finalize_output(plain or "")
        extra_btns = [] if isinstance(reply, str) else (reply.get("buttons") or [])
        extra_qr = [] if isinstance(reply, str) else (reply.get("quick_replies") or [])
        text, buttons, qr = messaging.enrich_reply(plain, db.get_draft(conv["id"]))
        buttons = messaging.normalize_buttons((buttons or []) + list(extra_btns))[:3]
        qr = messaging.normalize_quick_replies((qr or []) + list(extra_qr))[:13]
        att = []
        ia = messaging.interactive_attachment(buttons, qr)
        if ia:
            att = [ia]
        await deliver(conv, text, "bot", attachments=att)


async def deliver(conv: dict, text: str, sender: str, *, attachments: list | None = None,
                  meta_attachment_id: str | None = None, meta_attachment_type: str | None = None) -> dict:
    """Зберігає вихідне повідомлення, відправляє в Meta, оновлює статус (для бота — синхронно)."""
    fresh = db.get_conversation(conv["id"]) or conv
    msg = db.add_message(
        conv["id"], "out", sender, text or "", status="pending", attachments=attachments or [],
    )
    hub.publish({"type": "message", "conversation_id": conv["id"]})
    msg = await _finish_outbound(
        msg["id"], fresh,
        text=text or "",
        meta_attachment_id=meta_attachment_id,
        meta_attachment_type=meta_attachment_type,
        attachments=attachments,
    )
    return msg


async def _finish_outbound(
    msg_id: int,
    conv: dict,
    *,
    text: str = "",
    meta_attachment_id: str | None = None,
    meta_attachment_type: str | None = None,
    upload_path: str | None = None,
    upload_filename: str | None = None,
    upload_content_type: str | None = None,
    attachments: list | None = None,
) -> dict:
    """Upload (якщо треба) + send у Meta, оновлення статусу. Безпечно для BackgroundTasks."""
    fresh = db.get_conversation(conv["id"]) or conv
    healed = db.refresh_last_user_message_at(fresh["id"])
    fresh = db.get_conversation(conv["id"]) or fresh
    last_user_ts = healed or fresh.get("last_user_message_at")
    buttons: list[dict] = []
    quick_replies: list[dict] = []
    for a in attachments or []:
        if a.get("type") == "interactive":
            buttons = a.get("buttons") or []
            quick_replies = a.get("quick_replies") or []
            break
    try:
        att_id, att_type = meta_attachment_id, meta_attachment_type
        if upload_path and not att_id:
            data = Path(upload_path).read_bytes()
            att_id, att_type = await meta.upload_attachment(
                fresh["channel"], data, upload_filename or Path(upload_path).name, upload_content_type,
            )
        if att_id and att_type:
            mid = await meta.send_attachment(
                fresh["channel"], fresh["external_id"], att_id, att_type,
                last_user_ts,
            )
            if text.strip() or buttons or quick_replies:
                await meta.send_rich_message(
                    fresh["channel"], fresh["external_id"], text.strip(),
                    buttons=buttons, quick_replies=quick_replies,
                    last_user_ts=last_user_ts,
                )
        else:
            mid = await meta.send_rich_message(
                fresh["channel"], fresh["external_id"], text,
                buttons=buttons, quick_replies=quick_replies,
                last_user_ts=last_user_ts,
            )
        msg = db.set_message_result(msg_id, "sent", mid=mid)
    except meta.MetaError as e:
        log.warning("Відправка не вдалась (%s): %s", fresh["external_id"], e)
        err = str(e)
        # Бот: закрите вікно — прибираємо з стрічки, щоб не було «Не надіслано»
        row = db.get_message(msg_id) if hasattr(db, "get_message") else None
        sender = (row or {}).get("sender") or ""
        if "вікно відповіді закрите" in err.lower() and sender in ("bot", ""):
            try:
                db.delete_message(msg_id)
                msg = {"id": msg_id, "status": "dropped", "error": err}
            except Exception:
                msg = db.set_message_result(msg_id, "failed", error=err[:300])
        else:
            msg = db.set_message_result(msg_id, "failed", error=err[:300])
    except Exception as e:
        log.exception("Відправка зламалась (%s)", fresh["external_id"])
        msg = db.set_message_result(msg_id, "failed", error=str(e))
    hub.publish({"type": "message", "conversation_id": fresh["id"]})
    return msg


def queue_outbound(
    background: BackgroundTasks,
    conv: dict,
    text: str,
    sender: str,
    *,
    attachments: list | None = None,
    upload_path: str | None = None,
    upload_filename: str | None = None,
    upload_content_type: str | None = None,
) -> dict:
    """Миттєво кладе pending у БД; Meta — у фоні (UI не чекає Graph API)."""
    msg = db.add_message(
        conv["id"], "out", sender, text or "", status="pending", attachments=attachments or [],
    )
    hub.publish({"type": "message", "conversation_id": conv["id"]})
    background.add_task(
        _finish_outbound,
        msg["id"],
        conv,
        text=text or "",
        upload_path=upload_path,
        upload_filename=upload_filename,
        upload_content_type=upload_content_type,
        attachments=attachments,
    )
    return msg


# ---------- API адмінки ----------

def api_conv(c: dict) -> dict:
    c = dict(c)
    c["window"] = meta.window_status(c.get("last_user_message_at"))
    return c


@app.get("/api/conversations")
async def conversations(channel: str | None = None, q: str | None = None, unread: bool = False,
                        needs_human: bool = False, _: None = Depends(require_auth)):
    return [api_conv(c) for c in db.list_conversations(channel, q, unread, needs_human)]


@app.get("/api/conversations/{cid}/messages")
async def conversation_messages(
    cid: int,
    limit: int = 150,
    _: None = Depends(require_auth),
):
    conv = db.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Розмову не знайдено")
    db.mark_read(cid)
    conv = db.get_conversation(cid)
    lim = max(40, min(int(limit or 150), 500))
    return {"conversation": api_conv(conv), "messages": db.list_messages(cid, limit=lim)}


class SendBody(BaseModel):
    text: str = ""


@app.post("/api/conversations/{cid}/messages")
async def send_message(cid: int, body: SendBody, background: BackgroundTasks, _: None = Depends(require_auth)):
    from app import assist

    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Порожнє повідомлення")
    conv = db.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Розмову не знайдено")
    from app import automation, debounce

    assist.cancel_timer(cid)
    debounce.cancel(cid)
    db.set_mode(cid, "human")
    db.clear_needs_human(cid)
    if automation.is_shipment_message(text):
        automation.mark_shipment_handled(cid, text=text)
    msg = queue_outbound(background, conv, text, "operator")
    return {"message": msg, "conversation": api_conv(db.get_conversation(cid))}


@app.post("/api/conversations/{cid}/messages/upload")
async def send_message_upload(
    cid: int,
    background: BackgroundTasks,
    _: None = Depends(require_auth),
    text: str = Form(""),
    file: UploadFile = File(...),
):
    from app import assist, automation, debounce

    conv = db.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Розмову не знайдено")
    assist.cancel_timer(cid)
    debounce.cancel(cid)
    db.set_mode(cid, "human")
    db.clear_needs_human(cid)
    if automation.is_shipment_message(text or ""):
        automation.mark_shipment_handled(cid, text=text or "")

    data = await file.read()
    if not data:
        raise HTTPException(400, "Порожній файл")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(400, "Файл завеликий (макс 25 МБ)")

    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (file.filename or "file"))[:80]
    local_name = f"{int(time.time())}_{uuid.uuid4().hex[:8]}_{safe}"
    path = MEDIA_DIR / local_name
    path.write_bytes(data)
    att_type = meta.guess_attachment_type(file.filename or "file", file.content_type)
    attachments = [{"type": att_type, "url": f"/media/{local_name}", "name": file.filename or local_name}]

    msg = queue_outbound(
        background, conv, (text or "").strip(), "operator",
        attachments=attachments,
        upload_path=str(path),
        upload_filename=file.filename or local_name,
        upload_content_type=file.content_type,
    )
    return {"message": msg, "conversation": api_conv(db.get_conversation(cid))}


class ReactBody(BaseModel):
    reaction: str = ""


@app.post("/api/conversations/{cid}/messages/{msg_id}/reaction")
async def react_to_message(cid: int, msg_id: int, body: ReactBody, _: None = Depends(require_auth)):
    conv = db.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Розмову не знайдено")
    msg = db.get_message(msg_id)
    if not msg or msg.get("conversation_id") != cid:
        raise HTTPException(404, "Повідомлення не знайдено")
    if not msg.get("mid"):
        raise HTTPException(400, "На це повідомлення ще не можна поставити реакцію")
    allowed = {"", "love", "like", "wow", "haha", "sad", "angry"}
    reaction = (body.reaction or "").strip()
    if reaction not in allowed:
        raise HTTPException(400, "Невідома реакція")
    try:
        applied = await meta.send_reaction(conv["channel"], conv["external_id"], msg["mid"], reaction or None)
    except meta.MetaError as e:
        raise HTTPException(502, str(e)) from e
    saved = db.set_message_reaction(msg_id, applied)
    hub.publish({"type": "conversation", "conversation_id": cid})
    return {"message": saved, "reaction": applied}


class ModeBody(BaseModel):
    mode: str


@app.post("/api/conversations/{cid}/mode")
async def change_mode(cid: int, body: ModeBody, _: None = Depends(require_auth)):
    from app import assist

    if body.mode not in ("bot", "human"):
        raise HTTPException(400, "mode має бути bot або human")
    if not db.get_conversation(cid):
        raise HTTPException(404, "Розмову не знайдено")
    # Ручне перемикання скасовує відкладений takeover
    assist.cancel_timer(cid)
    db.set_mode(cid, body.mode)
    hub.publish({"type": "conversation", "conversation_id": cid})
    return api_conv(db.get_conversation(cid))


@app.post("/api/conversations/{cid}/handled")
async def mark_conversation_handled(cid: int, _: None = Depends(require_auth)):
    """Червоний чат: менеджер уже відповів / розібрав — зняти needs_human."""
    from app import assist

    if not db.get_conversation(cid):
        raise HTTPException(404, "Розмову не знайдено")
    assist.cancel_timer(cid)
    db.mark_handled(cid)
    hub.publish({"type": "conversation", "conversation_id": cid, "handled": True})
    return api_conv(db.get_conversation(cid))


class Rule(BaseModel):
    keywords: list[str]
    reply: str


class ChannelSettings(BaseModel):
    welcome: str
    fallback: str
    fallback_cooldown_min: int = 10
    rules: list[Rule]


class AgentSettings(BaseModel):
    name: str = "Максим"
    model: str = ""
    temperature: float = 0.4
    top_p: float = 0.9
    max_tokens: int = 320
    presence_penalty: float = 0.3
    frequency_penalty: float = 0.2
    memory_messages: int = 8
    memory_enabled: bool = True
    max_tool_loops: int = 6
    input_guardrails: bool = True
    stage_tool_filter: bool = True


class SettingsBody(BaseModel):
    auto_reply_enabled: bool
    night_schedule_enabled: bool = True
    ai_manager_enabled: bool = True
    channels: dict[str, ChannelSettings]
    agent: AgentSettings = AgentSettings()


@app.get("/api/stats")
async def stats(days: int = 30, _: None = Depends(require_auth)):
    return db.get_analytics(days)


# ---------- підключення Meta ----------

class ConnectionBody(BaseModel):
    app_id: str | None = None
    app_secret: str | None = None
    page_access_token: str | None = None
    verify_token: str | None = None
    graph_version: str | None = None
    human_agent_tag: bool | None = None
    dry_run: bool | None = None
    skip_signature_check: bool | None = None


@app.get("/api/connection")
async def get_connection(_: None = Depends(require_auth)):
    return {"config": conncfg.public_view(), "status": await conncfg.probe_status()}


@app.put("/api/connection")
async def put_connection(body: ConnectionBody, _: None = Depends(require_auth)):
    conncfg.save_meta(body.model_dump(exclude_none=True))
    return {"config": conncfg.public_view(), "status": await conncfg.probe_status()}


@app.post("/api/connection/probe")
async def probe_connection(_: None = Depends(require_auth)):
    return {"config": conncfg.public_view(), "status": await conncfg.probe_status()}


@app.post("/api/sync")
async def sync_inbox(request: Request, _: None = Depends(require_auth)):
    """Підтягнути Messenger + Instagram + перевірити підписки вебхуків."""
    cb = await _public_webhook_url(request)
    app_sub = await meta.ensure_app_webhook_subscriptions(cb)
    sub_fb = await meta.ensure_facebook_webhook_subscription()
    sub_ig = await meta.ensure_instagram_webhook_subscription()
    fb = await meta.sync_facebook(fetch_avatars=3)
    ig = await meta.sync_instagram(fetch_avatars=3)
    if fb.get("ok") or ig.get("ok"):
        hub.publish({"type": "sync"})
    return {
        "facebook": fb,
        "instagram": ig,
        "webhook_subscription": {"app": app_sub, "facebook": sub_fb, "instagram": sub_ig},
    }


@app.get("/api/catalog")
async def catalog_status(_: None = Depends(require_auth)):
    status = db.catalog_sync_status()
    status["stale"] = db.catalog_is_stale()
    status["sync_every_hours"] = cfg.catalog_sync_hours
    return status


@app.post("/api/catalog/sync")
async def catalog_sync_now(_: None = Depends(require_auth)):
    """Примусово оновити каталог і базу знань з LP-CRM / сайту."""
    result = await catalog.sync_catalog()
    return {"result": result, "status": db.catalog_sync_status()}


@app.post("/api/crm/probe")
async def crm_probe(_: None = Depends(require_auth)):
    """Перевірка ключів і ендпоінтів LP-CRM (каталог/залишки)."""
    from app import crm
    return await crm.probe()


async def _public_webhook_url(request: Request | None = None) -> str | None:
    """Публічний HTTPS callback для Meta webhooks (PUBLIC_BASE_URL / ngrok / request)."""
    import os
    base = (os.getenv("PUBLIC_BASE_URL") or "").rstrip("/")
    if base:
        return f"{base}/webhook"
    try:
        import httpx as _httpx
        async with _httpx.AsyncClient(timeout=2.0) as c:
            r = await c.get("http://127.0.0.1:4040/api/tunnels")
            tunnels = (r.json() or {}).get("tunnels") or []
            https = next(
                (t.get("public_url") for t in tunnels if str(t.get("public_url") or "").startswith("https://")),
                None,
            )
            if https:
                return f"{https.rstrip('/')}/webhook"
    except Exception:
        pass
    if request is not None:
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        if host and not host.startswith("127.") and "localhost" not in host:
            return f"{proto}://{host}/webhook"
    return None


def _oauth_redirect_uri(request: Request) -> str:
    # пріоритет: X-Forwarded-* від ngrok / проксі
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}/api/meta/oauth/callback"


@app.get("/api/meta/oauth/start")
async def oauth_start(request: Request, _: None = Depends(require_auth)):
    try:
        state = conncfg.create_oauth_state()
        url = conncfg.oauth_dialog_url(_oauth_redirect_uri(request), state)
    except ValueError as e:
        raise HTTPException(400, str(e))
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        "oauth_state", f"{state}.{conncfg.sign_oauth_cookie(state)}",
        max_age=600, httponly=True, samesite="lax", secure=cfg.cookie_secure,
    )
    return response


@app.get("/api/meta/oauth/callback")
async def oauth_callback(request: Request):
    """Після Facebook Login — зберігаємо page token і повертаємо в адмінку."""
    params = request.query_params
    if params.get("error"):
        msg = params.get("error_description") or params["error"]
        return RedirectResponse("/connection?oauth=error&msg=" + quote(msg[:160]))
    state = params.get("state", "")
    code = params.get("code", "")
    raw = request.cookies.get("oauth_state", "")
    try:
        saved_state, sig = raw.split(".", 1)
    except ValueError:
        saved_state, sig = "", ""
    if not state or state != saved_state or not hmac.compare_digest(sig, conncfg.sign_oauth_cookie(saved_state)):
        return RedirectResponse("/connection?oauth=error&msg=" + quote("bad_state"))
    if not conncfg.pop_oauth_state(state):
        return RedirectResponse("/connection?oauth=error&msg=" + quote("state_expired"))
    if not code:
        return RedirectResponse("/connection?oauth=error&msg=" + quote("no_code"))
    try:
        result = await conncfg.finish_oauth(code, _oauth_redirect_uri(request))
        log.info("OAuth OK: page=%s ig=%s", result.get("page_name"), result.get("ig_username"))
    except Exception as e:
        log.exception("OAuth failed")
        return RedirectResponse("/connection?oauth=error&msg=" + quote(str(e)[:160]))
    resp = RedirectResponse("/connection?oauth=ok")
    resp.delete_cookie("oauth_state")
    return resp


# ---------- база знань ----------

class KnowledgeBody(BaseModel):
    id: str | None = None
    topic: str = "general"
    title: str
    tags: list[str] | str = []
    body: str


@app.get("/api/knowledge")
async def api_knowledge_list(q: str = "", topic: str = "", _: None = Depends(require_auth)):
    from app import knowledge
    knowledge.ensure()
    items = knowledge.articles()
    topic = (topic or "").strip().lower()
    q = (q or "").strip().lower()
    if topic:
        items = [a for a in items if (a.get("topic") or "").lower() == topic]
    if q:
        items = [
            a for a in items
            if q in (a.get("title") or "").lower()
            or q in (a.get("body") or "").lower()
            or q in " ".join(a.get("tags") or []).lower()
            or q in (a.get("id") or "").lower()
        ]
    return {
        "ok": True,
        "articles": items,
        "topics": knowledge.topics(),
        "count": len(items),
    }


@app.get("/api/knowledge/{article_id}")
async def api_knowledge_get(article_id: str, _: None = Depends(require_auth)):
    from app import knowledge
    knowledge.ensure()
    item = db.get_knowledge(article_id)
    if not item:
        raise HTTPException(404, "Статтю не знайдено")
    return item


@app.put("/api/knowledge")
async def api_knowledge_put(body: KnowledgeBody, _: None = Depends(require_auth)):
    from app import knowledge
    try:
        saved = knowledge.save_article(body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "article": saved}


@app.delete("/api/knowledge/{article_id}")
async def api_knowledge_delete(article_id: str, _: None = Depends(require_auth)):
    from app import knowledge
    if not knowledge.delete_article(article_id):
        raise HTTPException(404, "Статтю не знайдено")
    return {"ok": True}


@app.post("/api/knowledge/refresh")
async def api_knowledge_refresh(_: None = Depends(require_auth)):
    from app import knowledge
    result = await knowledge.refresh_from_site()
    return result


class SizeChartBody(BaseModel):
    id: str | None = None
    model: str
    title: str | None = None
    category: str = "general"
    aliases: list[str] | str = []
    sizes: list[str] | str = "S,M,L,XL,2XL,3XL,4XL"
    rows: list[dict] = []
    notes: str = "Значення в см."


@app.get("/api/size-charts")
async def api_size_charts_list(_: None = Depends(require_auth)):
    from app import size_charts
    charts = size_charts.list_charts()
    return {"ok": True, "charts": charts, "count": len(charts)}


@app.put("/api/size-charts")
async def api_size_charts_put(body: SizeChartBody, _: None = Depends(require_auth)):
    from app import knowledge, size_charts
    try:
        chart = size_charts.build_from_form(body.model_dump())
        article = size_charts.chart_to_article(chart)
        saved = knowledge.save_article(article)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "article": saved, "chart": chart}


@app.get("/api/size-charts/template")
async def api_size_charts_template(_: None = Depends(require_auth)):
    return {
        "ok": True,
        "template": {
            "model": "",
            "category": "куртка",
            "aliases": "",
            "sizes": "S,M,L,XL,2XL,3XL,4XL",
            "notes": "Значення в см.",
            "rows": [
                {"label": "напівобхват грудей [A]", "values": "0,0,0,0,0,0,0"},
                {"label": "довжина рукава [B]", "values": "0,0,0,0,0,0,0"},
                {"label": "довжина по спині [C]", "values": "0,0,0,0,0,0,0"},
            ],
        },
        "categories": ["куртка", "штани", "худі", "general"],
    }


@app.get("/api/settings")
async def get_settings(_: None = Depends(require_auth)):
    return db.get_settings()


@app.put("/api/settings")
async def put_settings(body: SettingsBody, _: None = Depends(require_auth)):
    data = {
        "auto_reply_enabled": body.auto_reply_enabled,
        "night_schedule_enabled": body.night_schedule_enabled,
        "ai_manager_enabled": body.ai_manager_enabled,
        "channels": {k: v.model_dump() for k, v in body.channels.items() if k in ("facebook", "instagram")},
        "agent": body.agent.model_dump(),
    }
    db.save_settings(data)
    hub.publish({
        "type": "bot_power",
        "auto_reply_enabled": data["auto_reply_enabled"],
        "night_schedule_enabled": data["night_schedule_enabled"],
    })
    return db.get_settings()


class BotPowerBody(BaseModel):
    enabled: bool | None = None


@app.post("/api/bot-power")
async def toggle_bot_power(body: BotPowerBody | None = None, _: None = Depends(require_auth)):
    """Швидке вмикання/вимикання бота з шапки адмінки."""
    settings = db.get_settings()
    if body is not None and body.enabled is not None:
        settings["auto_reply_enabled"] = bool(body.enabled)
    else:
        settings["auto_reply_enabled"] = not bool(settings.get("auto_reply_enabled", True))
    db.save_settings(settings)
    hub.publish({
        "type": "bot_power",
        "auto_reply_enabled": bool(settings.get("auto_reply_enabled")),
        "night_schedule_enabled": bool(settings.get("night_schedule_enabled", True)),
    })
    return {
        "auto_reply_enabled": bool(settings.get("auto_reply_enabled")),
        "night_schedule_enabled": bool(settings.get("night_schedule_enabled", True)),
    }


@app.get("/api/stream")
async def stream(request: Request, _: None = Depends(require_auth)):
    q: asyncio.Queue = asyncio.Queue(maxsize=100)
    hub.queues.add(q)

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            hub.queues.discard(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- сторінки ----------

@app.get("/health")
async def health():
    return {"status": "ok"}


def _admin_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/")
async def index():
    return _admin_page()


@app.get("/analytics")
async def analytics_page():
    return _admin_page()


@app.get("/connection")
async def connection_page():
    return _admin_page()


@app.get("/knowledge")
async def knowledge_page():
    return _admin_page()


@app.get("/privacy", response_class=HTMLResponse)
async def privacy():
    """URL політики конфіденційності для Meta App settings."""
    from app import legal
    return legal.privacy_html()


@app.get("/terms", response_class=HTMLResponse)
async def terms():
    """URL користувацької угоди для Meta App settings."""
    from app import legal
    return legal.terms_html()


@app.get("/data-deletion", response_class=HTMLResponse)
async def data_deletion():
    """URL інструкцій видалення даних користувача (Meta App settings)."""
    from app import legal
    return legal.data_deletion_html()


if __name__ == "__main__":
    import os
    import uvicorn
    # reload=True на проді ламає вебхуки: SQLite WAL → watchfiles → рестарт посеред create_payment
    reload = os.getenv("UVICORN_RELOAD", "").strip().lower() in {"1", "true", "yes"}
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        reload=reload,
        reload_excludes=["data/*", "logs/*", ".venv/*", "**/__pycache__/*"] if reload else None,
    )
