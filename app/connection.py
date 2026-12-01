"""Підключення Meta: токени з БД (адмінка) з фолбеком на .env, статус, OAuth."""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from . import db
from .config import cfg

log = logging.getLogger("connection")

OAUTH_SCOPES = ",".join([
    "pages_show_list",
    "pages_messaging",
    "pages_manage_metadata",
    "pages_read_engagement",
    "instagram_basic",
    "instagram_manage_messages",
    "business_management",
])

_oauth_states: dict[str, float] = {}


def _mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 10:
        return "••••••••"
    return f"{value[:4]}…{value[-6:]}"


def get_meta() -> dict[str, Any]:
    """Активні налаштування Meta: оверрайди з БД + дефолти з .env."""
    saved = db.get_meta_connection()
    return {
        "app_id": (saved.get("app_id") or cfg.app_id or "").strip(),
        "app_secret": (saved.get("app_secret") or cfg.app_secret or "").strip(),
        "page_access_token": (saved.get("page_access_token") or cfg.page_access_token or "").strip(),
        "verify_token": (saved.get("verify_token") or cfg.verify_token or "").strip(),
        "graph_version": (saved.get("graph_version") or cfg.graph_version or "v27.0").strip(),
        "human_agent_tag": bool(saved["human_agent_tag"]) if "human_agent_tag" in saved else cfg.human_agent_tag,
        "dry_run": bool(saved["dry_run"]) if "dry_run" in saved else cfg.dry_run,
        "skip_signature_check": (
            bool(saved["skip_signature_check"]) if "skip_signature_check" in saved else cfg.skip_signature_check
        ),
        "page_id": saved.get("page_id") or "",
        "page_name": saved.get("page_name") or "",
        "ig_id": saved.get("ig_id") or "",
        "ig_username": saved.get("ig_username") or "",
    }


def graph_base() -> str:
    return f"https://graph.facebook.com/{get_meta()['graph_version']}"


def page_token() -> str:
    return get_meta()["page_access_token"]


def app_secret() -> str:
    return get_meta()["app_secret"]


def verify_token() -> str:
    return get_meta()["verify_token"]


def dry_run() -> bool:
    return bool(get_meta()["dry_run"])


def human_agent_tag() -> bool:
    return bool(get_meta()["human_agent_tag"])


def skip_signature_check() -> bool:
    return bool(get_meta()["skip_signature_check"])


def public_view() -> dict[str, Any]:
    m = get_meta()
    return {
        "app_id": m["app_id"],
        "app_secret_set": bool(m["app_secret"]),
        "app_secret_masked": _mask(m["app_secret"]),
        "page_access_token_set": bool(m["page_access_token"]),
        "page_access_token_masked": _mask(m["page_access_token"]),
        "verify_token": m["verify_token"],
        "graph_version": m["graph_version"],
        "human_agent_tag": m["human_agent_tag"],
        "dry_run": m["dry_run"],
        "skip_signature_check": m["skip_signature_check"],
        "page_id": m["page_id"],
        "page_name": m["page_name"],
        "ig_id": m["ig_id"],
        "ig_username": m["ig_username"],
        "oauth_ready": bool(m["app_id"] and m["app_secret"]),
    }


def save_meta(patch: dict[str, Any]) -> dict[str, Any]:
    cur = db.get_meta_connection()
    # порожній рядок для секретів = «не змінювати»
    for key in ("app_secret", "page_access_token"):
        if key in patch and not str(patch.get(key) or "").strip():
            patch.pop(key)
    for key in (
        "app_id", "app_secret", "page_access_token", "verify_token", "graph_version",
        "page_id", "page_name", "ig_id", "ig_username",
    ):
        if key in patch and patch[key] is not None:
            cur[key] = str(patch[key]).strip()
    for key in ("human_agent_tag", "dry_run", "skip_signature_check"):
        if key in patch and patch[key] is not None:
            cur[key] = bool(patch[key])
    db.save_meta_connection(cur)
    return public_view()


async def _fetch_page_with_ig(client: httpx.AsyncClient, page_id: str, token: str) -> dict[str, Any]:
    r = await client.get(
        f"{graph_base()}/{page_id}",
        params={
            "fields": "id,name,instagram_business_account{id,username,name}",
            "access_token": token,
        },
    )
    data = r.json() if r.content else {}
    if r.status_code >= 400 or "error" in data:
        raise ValueError((data.get("error") or {}).get("message") or r.text[:200])
    return data


async def _debug_token(client: httpx.AsyncClient, token: str) -> dict[str, Any]:
    """Розбір токена через app access token (не потребує pages_read_engagement)."""
    m = get_meta()
    app_id, secret = m.get("app_id") or "", m.get("app_secret") or ""
    if not app_id or not secret:
        return {}
    r = await client.get(
        f"{graph_base()}/debug_token",
        params={"input_token": token, "access_token": f"{app_id}|{secret}"},
    )
    data = (r.json() or {}).get("data") or {}
    return data if r.status_code == 200 else {}


async def probe_status() -> dict[str, Any]:
    """Перевіряє токен і повертає статус Facebook Page + Instagram."""
    m = get_meta()
    token = m["page_access_token"]
    result = {
        "facebook": {"active": False, "id": m["page_id"] or None, "name": m["page_name"] or None, "error": None},
        "instagram": {"active": False, "id": m["ig_id"] or None, "username": m["ig_username"] or None, "error": None},
        "dry_run": m["dry_run"],
        "token_set": bool(token),
        "token_actor": None,
        "token_scopes": [],
    }
    if not token:
        result["facebook"]["error"] = "Токен не задано"
        result["instagram"]["error"] = "Токен не задано"
        return result

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            dbg = await _debug_token(client, token)
            scopes = list(dbg.get("scopes") or [])
            result["token_scopes"] = scopes
            if dbg and dbg.get("is_valid") is False:
                err = (dbg.get("error") or {}).get("message") or "Токен невалідний"
                result["facebook"]["error"] = err
                result["instagram"]["error"] = err
                return result

            me = await client.get(
                f"{graph_base()}/me",
                params={"fields": "id,name", "access_token": token},
            )
            me_data = me.json() if me.content else {}
            me_ok = me.status_code < 400 and "error" not in me_data
            if me_ok:
                result["token_actor"] = {"id": me_data.get("id"), "name": me_data.get("name")}
            elif dbg.get("type") == "PAGE" and dbg.get("profile_id"):
                # PAGE-токен без pages_read_engagement: /me падає, але profile_id = Page ID
                result["token_actor"] = {
                    "id": str(dbg.get("profile_id")),
                    "name": m.get("page_name") or f"Page {dbg.get('profile_id')}",
                    "from_debug": True,
                }
            elif me.status_code >= 400 or "error" in me_data:
                err = (me_data.get("error") or {}).get("message") or me.text[:200]
                result["facebook"]["error"] = err
                result["instagram"]["error"] = err
                return result

            page = None
            token_page_id = str((result.get("token_actor") or {}).get("id") or "").strip()

            # 1) явний page_id з налаштувань — лише якщо збігається з токеном
            stored_pid = str(m.get("page_id") or "").strip()
            if stored_pid and (not token_page_id or stored_pid == token_page_id):
                try:
                    page = await _fetch_page_with_ig(client, stored_pid, token)
                except ValueError:
                    page = None
            elif stored_pid and token_page_id and stored_pid != token_page_id:
                log.warning(
                    "Stale page_id in settings %s ≠ token page %s — refreshing from token",
                    stored_pid, token_page_id,
                )

            # 2) /me як Page (звичайний Page Access Token)
            if page is None and me_ok:
                try:
                    page = await _fetch_page_with_ig(client, "me", token)
                except ValueError:
                    page = None
            if page is None and token_page_id:
                page = {
                    "id": token_page_id,
                    "name": (result.get("token_actor") or {}).get("name") or m.get("page_name") or "",
                }

            # 3) сторінки, доступні user / system user токену
            if page is None and me_ok:
                acc = await client.get(
                    f"{graph_base()}/me/accounts",
                    params={
                        "fields": "id,name,access_token,instagram_business_account{id,username,name}",
                        "access_token": token,
                    },
                )
                pages = (acc.json() or {}).get("data") or []
                if pages:
                    page = next((p for p in pages if p.get("instagram_business_account")), pages[0])
                    if page.get("access_token") and page["access_token"] != token:
                        save_meta({"page_access_token": page["access_token"]})
                        token = page["access_token"]

            # 4) PAGE token через debug_token.profile_id
            if page is None and dbg.get("type") == "PAGE" and dbg.get("profile_id"):
                page = {
                    "id": str(dbg["profile_id"]),
                    "name": m.get("page_name") or f"Page {dbg['profile_id']}",
                }
                # перевіримо, що Messenger API відповідає
                conv = await client.get(
                    f"{graph_base()}/{page['id']}/conversations",
                    params={"platform": "messenger", "limit": 1, "access_token": token},
                )
                if conv.status_code >= 400:
                    err = ((conv.json() or {}).get("error") or {}).get("message") or conv.text[:200]
                    result["facebook"]["error"] = err
                    page = None
                elif not m.get("page_name") or str(m.get("page_name") or "").startswith("Page "):
                    # без pages_read_engagement ім'я з Graph не читається — підтягнемо з публічної сторінки
                    try:
                        pub = await client.get(
                            f"https://www.facebook.com/{page['id']}",
                            headers={"User-Agent": "Mozilla/5.0"},
                            follow_redirects=True,
                        )
                        import re
                        title = re.search(r'property="og:title" content="([^"]+)"', pub.text or "")
                        if title and title.group(1).strip():
                            page["name"] = title.group(1).strip()
                    except httpx.HTTPError:
                        pass

            if page and page.get("id"):
                ig = page.get("instagram_business_account") or {}
                result["facebook"] = {
                    "active": True,
                    "id": page.get("id"),
                    "name": page.get("name"),
                    "error": None,
                }
                if ig.get("id"):
                    result["instagram"] = {
                        "active": True,
                        "id": ig.get("id"),
                        "username": ig.get("username") or ig.get("name"),
                        "error": None,
                    }
                else:
                    # збережемо попередній IG, якщо токен ще його вміє
                    has_ig_scope = "instagram_manage_messages" in scopes or "instagram_basic" in scopes
                    keep_ig = bool(m.get("ig_id") and has_ig_scope)
                    result["instagram"] = {
                        "active": keep_ig,
                        "id": (m.get("ig_id") or None),
                        "username": (m.get("ig_username") or None),
                        "error": None if keep_ig else (
                            "У токені немає Instagram-дозволів (instagram_manage_messages). "
                            "Потрібен один Page Access Token з правами і на Messenger, і на Instagram."
                            if scopes and not has_ig_scope
                            else "Instagram Professional не привʼязаний до цієї сторінки"
                        ),
                    }
                patch = {
                    "page_id": result["facebook"]["id"] or "",
                    "page_name": result["facebook"]["name"] or "",
                }
                if result["instagram"]["active"]:
                    patch["ig_id"] = result["instagram"]["id"] or ""
                    patch["ig_username"] = result["instagram"]["username"] or ""
                elif "instagram_manage_messages" not in scopes and "instagram_basic" not in scopes:
                    # Messenger-only токен — не чіпаємо збережений ig_id у БД, але статус не active
                    pass
                save_meta(patch)
            else:
                actor = (result["token_actor"] or {}).get("name") or "токен"
                if not result["facebook"].get("error"):
                    result["facebook"] = {
                        "active": False,
                        "id": None,
                        "name": None,
                        "error": (
                            f"Токен валідний ({actor}), але Facebook Page не призначена. "
                            "Признач Page System User у Business Manager або «Увійти через Facebook»."
                        ),
                    }

            # System User / Instagram Login: акаунти з /me/assigned_instagram_accounts
            if not result["instagram"]["active"] and me_ok:
                ig_acc = await client.get(
                    f"{graph_base()}/me/assigned_instagram_accounts",
                    params={"fields": "id,username,name", "access_token": token},
                )
                ig_list = (ig_acc.json() or {}).get("data") or []
                if ig_list:
                    ig = ig_list[0]
                    result["instagram"] = {
                        "active": True,
                        "id": ig.get("id"),
                        "username": ig.get("username") or ig.get("name"),
                        "error": None,
                    }
                    save_meta({
                        "ig_id": result["instagram"]["id"] or "",
                        "ig_username": result["instagram"]["username"] or "",
                    })
                elif not result["instagram"].get("error"):
                    result["instagram"]["error"] = "Instagram-акаунт не призначений цьому токену"
    except httpx.HTTPError as e:
        msg = f"Мережева помилка: {e}"
        result["facebook"]["error"] = msg
        result["instagram"]["error"] = msg
    return result


def create_oauth_state() -> str:
    state = secrets.token_urlsafe(24)
    now = time.time()
    for k, exp in list(_oauth_states.items()):
        if exp < now:
            _oauth_states.pop(k, None)
    _oauth_states[state] = now + 600
    return state


def pop_oauth_state(state: str) -> bool:
    exp = _oauth_states.pop(state, None)
    return bool(exp and exp >= time.time())


def oauth_dialog_url(redirect_uri: str, state: str) -> str:
    m = get_meta()
    if not m["app_id"]:
        raise ValueError("APP_ID порожній")
    q = urlencode({
        "client_id": m["app_id"],
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": OAUTH_SCOPES,
        "response_type": "code",
    })
    return f"https://www.facebook.com/{m['graph_version']}/dialog/oauth?{q}"


async def finish_oauth(code: str, redirect_uri: str) -> dict[str, Any]:
    m = get_meta()
    if not m["app_id"] or not m["app_secret"]:
        raise ValueError("Потрібні APP_ID і APP_SECRET")

    async with httpx.AsyncClient(timeout=20) as client:
        # short-lived user token
        r = await client.get(
            f"{graph_base()}/oauth/access_token",
            params={
                "client_id": m["app_id"],
                "client_secret": m["app_secret"],
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )
        data = r.json()
        if "access_token" not in data:
            raise ValueError((data.get("error") or {}).get("message") or "Не вдалось обміняти code")
        short = data["access_token"]

        # long-lived user token
        r2 = await client.get(
            f"{graph_base()}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": m["app_id"],
                "client_secret": m["app_secret"],
                "fb_exchange_token": short,
            },
        )
        long_data = r2.json()
        user_token = long_data.get("access_token") or short

        # pages
        r3 = await client.get(
            f"{graph_base()}/me/accounts",
            params={
                "fields": "id,name,access_token,instagram_business_account{id,username,name}",
                "access_token": user_token,
            },
        )
        pages_data = r3.json()
        pages = pages_data.get("data") or []
        if not pages:
            raise ValueError("Немає сторінок з правами messaging. Перевір ролі в Business Manager.")

        # беремо першу з Instagram, інакше першу
        page = next((p for p in pages if p.get("instagram_business_account")), pages[0])
        ig = page.get("instagram_business_account") or {}
        save_meta({
            "page_access_token": page.get("access_token") or "",
            "page_id": page.get("id") or "",
            "page_name": page.get("name") or "",
            "ig_id": ig.get("id") or "",
            "ig_username": ig.get("username") or ig.get("name") or "",
            "dry_run": False,
        })
        return {
            "ok": True,
            "page_id": page.get("id"),
            "page_name": page.get("name"),
            "ig_id": ig.get("id"),
            "ig_username": ig.get("username") or ig.get("name"),
            "pages_found": len(pages),
        }


def sign_oauth_cookie(state: str) -> str:
    return hmac.new(cfg.session_secret.encode(), state.encode(), hashlib.sha256).hexdigest()
