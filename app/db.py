"""SQLite-сховище: розмови, повідомлення, налаштування."""
import copy
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .config import cfg
from .defaults import DEFAULT_SETTINGS

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,                -- 'facebook' | 'instagram'
    external_id TEXT NOT NULL,            -- PSID (FB) або IGSID (IG)
    name TEXT,
    username TEXT,
    mode TEXT NOT NULL DEFAULT 'bot',     -- 'bot' | 'human'
    unread INTEGER NOT NULL DEFAULT 0,
    last_text TEXT,
    last_message_at INTEGER NOT NULL,
    last_user_message_at INTEGER,
    created_at INTEGER NOT NULL,
    UNIQUE(channel, external_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    direction TEXT NOT NULL,              -- 'in' | 'out'
    sender TEXT NOT NULL,                 -- 'user' | 'bot' | 'operator' | 'page'
    text TEXT NOT NULL,
    mid TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'sent',  -- 'pending' | 'sent' | 'failed'
    error TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_conv_last ON conversations(last_message_at DESC);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_products (
    id INTEGER PRIMARY KEY,
    slug TEXT,
    name TEXT,
    price INTEGER,
    old_price INTEGER,
    stock INTEGER,
    in_stock INTEGER,
    category TEXT,
    sizes TEXT,
    description TEXT,
    url TEXT,
    images TEXT,
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS rag_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    ref TEXT NOT NULL,
    text TEXT NOT NULL,
    embedding TEXT,
    updated_at INTEGER NOT NULL,
    UNIQUE(source, ref)
);
CREATE TABLE IF NOT EXISTS knowledge_articles (
    id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    title TEXT NOT NULL,
    tags TEXT NOT NULL,
    body TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'static',
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_drafts (
    conversation_id INTEGER PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_memory (
    conversation_id INTEGER PRIMARY KEY,
    summary TEXT NOT NULL DEFAULT '',
    until_id INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    loops INTEGER NOT NULL DEFAULT 0,
    tools_json TEXT NOT NULL DEFAULT '[]',
    guardrail TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_turns_conv ON agent_turns(conversation_id, created_at DESC);
CREATE TABLE IF NOT EXISTS catalog_sync (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    synced_at INTEGER NOT NULL DEFAULT 0,
    products INTEGER NOT NULL DEFAULT 0,
    chunks INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    source TEXT NOT NULL DEFAULT 'feed'
);
CREATE INDEX IF NOT EXISTS idx_catalog_name ON catalog_products(name);
CREATE INDEX IF NOT EXISTS idx_catalog_category ON catalog_products(category);
CREATE INDEX IF NOT EXISTS idx_catalog_stock ON catalog_products(in_stock);
CREATE INDEX IF NOT EXISTS idx_rag_source ON rag_chunks(source);
CREATE INDEX IF NOT EXISTS idx_knowledge_topic ON knowledge_articles(topic);
"""


@contextmanager
def conn():
    c = sqlite3.connect(cfg.db_path, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db() -> None:
    Path(cfg.db_path).parent.mkdir(parents=True, exist_ok=True)
    with conn() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(conversations)").fetchall()}
        if "avatar_url" not in cols:
            c.execute("ALTER TABLE conversations ADD COLUMN avatar_url TEXT")
        msg_cols = {r[1] for r in c.execute("PRAGMA table_info(messages)").fetchall()}
        if "attachments" not in msg_cols:
            c.execute("ALTER TABLE messages ADD COLUMN attachments TEXT")
        if "reaction" not in msg_cols:
            c.execute("ALTER TABLE messages ADD COLUMN reaction TEXT")
        cat_cols = {r[1] for r in c.execute("PRAGMA table_info(catalog_products)").fetchall()}
        if cat_cols and "images" not in cat_cols:
            c.execute("ALTER TABLE catalog_products ADD COLUMN images TEXT")
        if cat_cols and "facts" not in cat_cols:
            c.execute("ALTER TABLE catalog_products ADD COLUMN facts TEXT")
        if "needs_human" not in cols:
            c.execute("ALTER TABLE conversations ADD COLUMN needs_human INTEGER NOT NULL DEFAULT 0")
        if "handoff_reason" not in cols:
            c.execute("ALTER TABLE conversations ADD COLUMN handoff_reason TEXT")
        _ensure_fts(c)
        row = c.execute("SELECT id FROM catalog_sync WHERE id=1").fetchone()
        if not row:
            c.execute(
                "INSERT INTO catalog_sync(id, synced_at, products, chunks, ok) VALUES(1, 0, 0, 0, 0)"
            )
        # Якщо товари вже є, а FTS порожній — перебудувати індекс без нового фіда.
        cat_n = c.execute("SELECT COUNT(*) FROM catalog_products").fetchone()[0]
        fts_n = c.execute("SELECT COUNT(*) FROM catalog_fts").fetchone()[0]
        if cat_n and not fts_n:
            _rebuild_catalog_fts(c)
        kn_n = c.execute("SELECT COUNT(*) FROM knowledge_articles").fetchone()[0]
        kfts_n = c.execute("SELECT COUNT(*) FROM knowledge_fts").fetchone()[0]
        if kn_n and not kfts_n:
            _rebuild_knowledge_fts(c)


def _ensure_fts(c: sqlite3.Connection) -> None:
    c.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS catalog_fts USING fts5("
        "product_id UNINDEXED, name, category, fabric, colors, body, "
        "tokenize = 'unicode61 remove_diacritics 2')"
    )
    c.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5("
        "article_id UNINDEXED, title, tags, body, "
        "tokenize = 'unicode61 remove_diacritics 2')"
    )


def now() -> int:
    return int(time.time())


# ---------- conversations ----------

def upsert_conversation(channel: str, external_id: str) -> tuple[dict, bool]:
    with conn() as c:
        row = c.execute(
            "SELECT * FROM conversations WHERE channel=? AND external_id=?", (channel, external_id)
        ).fetchone()
        if row:
            return dict(row), False
        t = now()
        cur = c.execute(
            "INSERT INTO conversations(channel, external_id, created_at, last_message_at) VALUES(?,?,?,?)",
            (channel, external_id, t, t),
        )
        row = c.execute("SELECT * FROM conversations WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row), True


def get_conversation(conv_id: int) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        return dict(row) if row else None


def list_conversations(
    channel: str | None = None,
    q: str | None = None,
    unread_only: bool = False,
    needs_human_only: bool = False,
) -> list[dict]:
    sql = "SELECT * FROM conversations WHERE 1=1"
    args: list = []
    if channel in ("facebook", "instagram"):
        sql += " AND channel=?"
        args.append(channel)
    if unread_only:
        sql += " AND unread>0"
    if needs_human_only:
        sql += " AND needs_human=1"
    if q:
        like = f"%{q.strip()}%"
        sql += (" AND (name LIKE ? OR username LIKE ? OR external_id LIKE ? OR last_text LIKE ?"
                " OR id IN (SELECT conversation_id FROM messages WHERE text LIKE ?))")
        args += [like] * 5
    sql += " ORDER BY needs_human DESC, last_message_at DESC LIMIT 300"
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def repair_conversation_previews() -> int:
    """Перераховує last_text / last_message_at з таблиці messages."""
    fixed = 0
    with conn() as c:
        rows = c.execute("SELECT id FROM conversations").fetchall()
        for row in rows:
            cid = row["id"]
            last = c.execute(
                "SELECT text, created_at, direction FROM messages WHERE conversation_id=? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (cid,),
            ).fetchone()
            if not last:
                continue
            last_user = c.execute(
                "SELECT MAX(created_at) FROM messages WHERE conversation_id=? AND direction='in'",
                (cid,),
            ).fetchone()[0]
            c.execute(
                "UPDATE conversations SET last_text=?, last_message_at=?, last_user_message_at=COALESCE(?, last_user_message_at) WHERE id=?",
                (last["text"][:120], last["created_at"], last_user, cid),
            )
            fixed += 1
    return fixed


def set_mode(conv_id: int, mode: str) -> None:
    with conn() as c:
        if mode == "bot":
            c.execute(
                "UPDATE conversations SET mode='bot', needs_human=0, handoff_reason='' WHERE id=?",
                (conv_id,),
            )
        else:
            # Перехід на людину = менеджер узяв чат; червону мітку знімаємо
            c.execute(
                "UPDATE conversations SET mode='human', needs_human=0, handoff_reason='' WHERE id=?",
                (conv_id,),
            )


def mark_handled(conv_id: int) -> None:
    """Менеджер уже відповів / розібрав — зняти needs_human, mode=human."""
    with conn() as c:
        c.execute(
            "UPDATE conversations SET mode='human', needs_human=0, handoff_reason='' WHERE id=?",
            (conv_id,),
        )


def mark_needs_human(conv_id: int, reason: str) -> None:
    with conn() as c:
        c.execute(
            "UPDATE conversations SET mode='human', needs_human=1, handoff_reason=? WHERE id=?",
            ((reason or "потрібен менеджер")[:200], conv_id),
        )


def flag_needs_human(conv_id: int) -> None:
    """Нове повідомлення в чаті, який уже на людині."""
    with conn() as c:
        c.execute("UPDATE conversations SET needs_human=1 WHERE id=?", (conv_id,))


def clear_needs_human(conv_id: int) -> None:
    with conn() as c:
        c.execute("UPDATE conversations SET needs_human=0 WHERE id=?", (conv_id,))


def has_recent_outbound(conv_id: int, seconds: int = 180) -> bool:
    with conn() as c:
        row = c.execute(
            "SELECT 1 FROM messages WHERE conversation_id=? AND direction='out' "
            "AND sender IN ('bot','operator') AND created_at>=? LIMIT 1",
            (conv_id, now() - seconds),
        ).fetchone()
        return bool(row)


def mark_read(conv_id: int) -> None:
    with conn() as c:
        c.execute("UPDATE conversations SET unread=0 WHERE id=?", (conv_id,))


def update_profile(
    conv_id: int,
    name: str | None = None,
    username: str | None = None,
    avatar_url: str | None = None,
) -> None:
    with conn() as c:
        c.execute(
            "UPDATE conversations SET name=COALESCE(?, name), username=COALESCE(?, username),"
            " avatar_url=COALESCE(?, avatar_url) WHERE id=?",
            (name, username, avatar_url, conv_id),
        )


# ---------- messages ----------

def _preview_text(text: str, attachments: list | None) -> str:
    t = (text or "").strip()
    if t:
        return t[:120]
    if not attachments:
        return ""
    kinds = {a.get("type") for a in attachments}
    if "image" in kinds:
        return "📷 Фото"
    if "video" in kinds:
        return "🎬 Відео"
    if "audio" in kinds:
        return "🎵 Аудіо"
    return "📎 Файл"


def _encode_attachments(attachments: list | None) -> str | None:
    if not attachments:
        return None
    return json.dumps(attachments, ensure_ascii=False)


def _decode_message(row: dict) -> dict:
    m = dict(row)
    raw = m.get("attachments")
    if isinstance(raw, str) and raw:
        try:
            m["attachments"] = json.loads(raw)
        except (ValueError, TypeError):
            m["attachments"] = []
    elif not raw:
        m["attachments"] = []
    return m


def add_message(conv_id: int, direction: str, sender: str, text: str, *, mid: str | None = None,
                ts: int | None = None, status: str = "sent", error: str | None = None,
                bump_unread: bool = True, attachments: list | None = None) -> dict | None:
    """Повертає None, якщо повідомлення з таким mid уже є (повторна доставка вебхука)."""
    ts = ts or now()
    preview = _preview_text(text, attachments)
    try:
        with conn() as c:
            cur = c.execute(
                "INSERT INTO messages(conversation_id, direction, sender, text, mid, status, error, created_at, attachments)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (conv_id, direction, sender, text or "", mid, status, error, ts, _encode_attachments(attachments)),
            )
            # preview оновлюємо для новішого повідомлення або якщо preview ще порожній
            row = c.execute(
                "SELECT last_message_at, last_text, last_user_message_at FROM conversations WHERE id=?",
                (conv_id,),
            ).fetchone()
            last_at = (row["last_message_at"] if row else 0) or 0
            has_preview = bool(row and row["last_text"])
            newer = ts >= last_at or not has_preview
            if direction == "in":
                if bump_unread:
                    c.execute("UPDATE conversations SET unread=unread+1 WHERE id=?", (conv_id,))
                if newer:
                    c.execute(
                        "UPDATE conversations SET last_message_at=?, last_text=?, last_user_message_at=? WHERE id=?",
                        (max(ts, last_at), preview, ts, conv_id),
                    )
                else:
                    c.execute(
                        "UPDATE conversations SET last_user_message_at=CASE "
                        "WHEN last_user_message_at IS NULL OR last_user_message_at<? THEN ? ELSE last_user_message_at END "
                        "WHERE id=?",
                        (ts, ts, conv_id),
                    )
            elif newer:
                c.execute(
                    "UPDATE conversations SET last_message_at=?, last_text=? WHERE id=?",
                    (max(ts, last_at), preview, conv_id),
                )
            return _decode_message(dict(c.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone()))
    except sqlite3.IntegrityError:
        return None


def get_message(msg_id: int) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        return _decode_message(dict(row)) if row else None


def patch_message_text(msg_id: int, text: str, *, conv_id: int | None = None) -> None:
    """Оновлює текст inbound після enrich (caption/vision), щоб історія знала модель."""
    text = (text or "").strip()
    if not msg_id or not text:
        return
    with conn() as c:
        c.execute("UPDATE messages SET text=? WHERE id=?", (text, msg_id))
        if conv_id:
            preview = _preview_text(text, None)
            c.execute(
                "UPDATE conversations SET last_text=? WHERE id=? AND last_message_at=("
                "SELECT created_at FROM messages WHERE id=?)",
                (preview, conv_id, msg_id),
            )


def set_message_reaction(msg_id: int, reaction: str | None) -> dict | None:
    with conn() as c:
        c.execute("UPDATE messages SET reaction=? WHERE id=?", (reaction or None, msg_id))
        row = c.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        return _decode_message(dict(row)) if row else None


def set_reaction_by_mid(mid: str, reaction: str | None) -> None:
    if not mid:
        return
    with conn() as c:
        c.execute("UPDATE messages SET reaction=? WHERE mid=?", (reaction or None, mid))


def set_message_result(msg_id: int, status: str, mid: str | None = None, error: str | None = None) -> dict:
    with conn() as c:
        try:
            c.execute(
                "UPDATE messages SET status=?, mid=COALESCE(mid, ?), error=? WHERE id=?",
                (status, mid, error, msg_id),
            )
        except sqlite3.IntegrityError:  # mid уже зайнятий (echo прийшов раніше)
            c.execute("UPDATE messages SET status=?, error=? WHERE id=?", (status, error, msg_id))
        return _decode_message(dict(c.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()))


def delete_message(msg_id: int) -> bool:
    """Прибирає повідомлення (проактивний follow-up, який Meta відхилила)."""
    with conn() as c:
        cur = c.execute("DELETE FROM messages WHERE id=?", (msg_id,))
        return cur.rowcount > 0


def mark_outbound_status(conv_id: int, *, mids: list[str] | None = None, watermark: int | None = None,
                         status: str = "delivered") -> int:
    """Оновлює статус вихідних повідомлень (delivered/seen) за mid або watermark."""
    order = {"pending": 0, "sent": 1, "delivered": 2, "seen": 3, "failed": -1}
    want = order.get(status, 0)
    with conn() as c:
        rows = []
        if mids:
            q = ",".join("?" * len(mids))
            rows = c.execute(
                f"SELECT id, status FROM messages WHERE conversation_id=? AND direction='out' AND mid IN ({q})",
                [conv_id, *mids],
            ).fetchall()
        elif watermark is not None:
            rows = c.execute(
                "SELECT id, status FROM messages WHERE conversation_id=? AND direction='out' AND created_at<=?",
                (conv_id, int(watermark)),
            ).fetchall()
        n = 0
        for row in rows:
            cur = order.get(row["status"], 0)
            if cur >= 0 and want > cur:
                c.execute("UPDATE messages SET status=? WHERE id=?", (status, row["id"]))
                n += 1
        return n


def list_messages(conv_id: int, limit: int = 500) -> list[dict]:
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM (SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at DESC, id DESC LIMIT ?)"
            " ORDER BY created_at ASC, id ASC",
            (conv_id, limit),
        ).fetchall()
        return [_decode_message(dict(r)) for r in rows]


def count_out(conv_id: int) -> int:
    with conn() as c:
        return c.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id=? AND direction='out'", (conv_id,)
        ).fetchone()[0]


def last_inbound_ts(conv_id: int) -> int | None:
    """Unix ts останнього inbound — для вікна Meta 24h."""
    with conn() as c:
        row = c.execute(
            "SELECT MAX(created_at) FROM messages WHERE conversation_id=? AND direction='in'",
            (conv_id,),
        ).fetchone()
    val = row[0] if row else None
    return int(val) if val else None


def refresh_last_user_message_at(conv_id: int) -> int | None:
    """Підтягує last_user_message_at з фактичного inbound (після debounce / race)."""
    ts = last_inbound_ts(conv_id)
    if not ts:
        return None
    with conn() as c:
        c.execute(
            "UPDATE conversations SET last_user_message_at=CASE "
            "WHEN last_user_message_at IS NULL OR last_user_message_at<? THEN ? "
            "ELSE last_user_message_at END WHERE id=?",
            (ts, ts, conv_id),
        )
    return ts


def last_bot_ts(conv_id: int) -> int:
    with conn() as c:
        row = c.execute(
            "SELECT MAX(created_at) FROM messages WHERE conversation_id=? AND sender='bot'", (conv_id,)
        ).fetchone()
        return row[0] or 0


def attach_echo(conv_id: int, mid: str, text: str) -> bool:
    """Echo від Meta про повідомлення, яке ми самі щойно відправили через API → не дублюємо його."""
    with conn() as c:
        if c.execute("SELECT 1 FROM messages WHERE mid=?", (mid,)).fetchone():
            return True
        row = c.execute(
            "SELECT id FROM messages WHERE conversation_id=? AND direction='out' AND sender IN ('bot','operator')"
            " AND created_at>=? AND INSTR(text, ?)>0 ORDER BY id DESC LIMIT 1",
            (conv_id, now() - 180, text),
        ).fetchone()
        if not row:
            return False
        try:
            c.execute("UPDATE messages SET mid=COALESCE(mid, ?) WHERE id=?", (mid, row["id"]))
        except sqlite3.IntegrityError:
            pass
        return True


# ---------- analytics ----------

def _parse_draft_json(raw) -> dict:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _sales_kpis(c: sqlite3.Connection, start: int) -> dict:
    """Замовлення, CRM і оплати агента за період: чернетки + повідомлення бота."""
    recap_ids = {
        int(row[0])
        for row in c.execute(
            "SELECT DISTINCT conversation_id FROM messages"
            " WHERE sender='bot' AND created_at>=?"
            " AND text LIKE 'Перевіримо замовлення%'",
            (start,),
        )
    }
    confirm_ids = {
        int(row[0])
        for row in c.execute(
            "SELECT DISTINCT conversation_id FROM messages"
            " WHERE sender='bot' AND created_at>=?"
            " AND text LIKE '%Замовлення підтвердили%'",
            (start,),
        )
    }
    crm_msg_ids = {
        int(row[0])
        for row in c.execute(
            "SELECT DISTINCT conversation_id FROM messages"
            " WHERE sender='bot' AND created_at>=?"
            " AND text LIKE '%Передали в CRM%'",
            (start,),
        )
    }
    paid_msg_ids = {
        int(row[0])
        for row in c.execute(
            "SELECT DISTINCT conversation_id FROM messages"
            " WHERE sender='bot' AND created_at>=?"
            " AND text LIKE '%Оплату отримали%'",
            (start,),
        )
    }

    closed = set(recap_ids) | set(confirm_ids)
    confirmed = set(confirm_ids)
    crm = set(crm_msg_ids)
    paid = set(paid_msg_ids)
    pay_choice = set()

    for row in c.execute("SELECT conversation_id, data, updated_at FROM agent_drafts"):
        draft = _parse_draft_json(row["data"])
        cid = int(row["conversation_id"])
        paid_at = _as_int(draft.get("paid_at"))
        in_period = (
            _as_int(row["updated_at"]) >= start
            or paid_at >= start
            or cid in closed
            or cid in crm_msg_ids
            or cid in paid_msg_ids
        )
        if not in_period:
            continue
        if draft.get("order_confirmed"):
            closed.add(cid)
            confirmed.add(cid)
        if draft.get("crm_sent") or draft.get("crm_id"):
            crm.add(cid)
        method = draft.get("payment_notified") or draft.get("payment_method")
        if method in ("cod", "full"):
            pay_choice.add(cid)
        paid_ok = bool(
            draft.get("paid_notified")
            or draft.get("payment_status") == "success"
            or paid_at
        )
        # Післяплата вважається прийнятою, коли агент уже передав замовлення в CRM.
        cod_ok = method == "cod" and bool(draft.get("crm_sent") or draft.get("crm_id"))
        if paid_ok or cod_ok:
            paid.add(cid)

    return {
        "orders_closed": len(closed),
        "orders_recap": len(recap_ids),
        "orders_confirmed": len(confirmed),
        "crm_added": len(crm),
        "payments_accepted": len(paid),
        "payment_choices": len(pay_choice),
    }


def get_analytics(days: int = 30) -> dict:
    days = max(1, min(int(days), 90))
    t = now()
    day_sec = 86400
    start = t - days * day_sec
    today_start = t - (t % day_sec)
    week_start = t - 7 * day_sec

    with conn() as c:
        total_convs = c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        by_channel = {
            row["channel"]: row["n"]
            for row in c.execute(
                "SELECT channel, COUNT(*) AS n FROM conversations GROUP BY channel"
            )
        }
        unread = c.execute("SELECT COALESCE(SUM(unread),0) FROM conversations").fetchone()[0]
        mode_bot = c.execute("SELECT COUNT(*) FROM conversations WHERE mode='bot'").fetchone()[0]
        mode_human = c.execute("SELECT COUNT(*) FROM conversations WHERE mode='human'").fetchone()[0]
        new_today = c.execute(
            "SELECT COUNT(*) FROM conversations WHERE created_at>=?", (today_start,)
        ).fetchone()[0]
        new_week = c.execute(
            "SELECT COUNT(*) FROM conversations WHERE created_at>=?", (week_start,)
        ).fetchone()[0]
        active_week = c.execute(
            "SELECT COUNT(*) FROM conversations WHERE last_message_at>=?", (week_start,)
        ).fetchone()[0]

        msg_total = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        msg_in = c.execute("SELECT COUNT(*) FROM messages WHERE direction='in'").fetchone()[0]
        msg_out = c.execute("SELECT COUNT(*) FROM messages WHERE direction='out'").fetchone()[0]
        by_sender = {
            row["sender"]: row["n"]
            for row in c.execute(
                "SELECT sender, COUNT(*) AS n FROM messages WHERE direction='out' GROUP BY sender"
            )
        }
        failed = c.execute("SELECT COUNT(*) FROM messages WHERE status='failed'").fetchone()[0]
        msg_today = c.execute(
            "SELECT COUNT(*) FROM messages WHERE created_at>=?", (today_start,)
        ).fetchone()[0]
        msg_week = c.execute(
            "SELECT COUNT(*) FROM messages WHERE created_at>=?", (week_start,)
        ).fetchone()[0]

        conv_days = {
            row["d"]: row["n"]
            for row in c.execute(
                "SELECT date(created_at, 'unixepoch', 'localtime') AS d, COUNT(*) AS n"
                " FROM conversations WHERE created_at>=? GROUP BY d",
                (start,),
            )
        }
        msg_days = {
            row["d"]: row["n"]
            for row in c.execute(
                "SELECT date(created_at, 'unixepoch', 'localtime') AS d, COUNT(*) AS n"
                " FROM messages WHERE created_at>=? GROUP BY d",
                (start,),
            )
        }
        msg_in_days = {
            row["d"]: row["n"]
            for row in c.execute(
                "SELECT date(created_at, 'unixepoch', 'localtime') AS d, COUNT(*) AS n"
                " FROM messages WHERE created_at>=? AND direction='in' GROUP BY d",
                (start,),
            )
        }
        msg_out_days = {
            row["d"]: row["n"]
            for row in c.execute(
                "SELECT date(created_at, 'unixepoch', 'localtime') AS d, COUNT(*) AS n"
                " FROM messages WHERE created_at>=? AND direction='out' GROUP BY d",
                (start,),
            )
        }
        channel_msgs = {
            row["channel"]: row["n"]
            for row in c.execute(
                "SELECT c.channel, COUNT(*) AS n FROM messages m"
                " JOIN conversations c ON c.id=m.conversation_id"
                " WHERE m.created_at>=? GROUP BY c.channel",
                (start,),
            )
        }
        sales = _sales_kpis(c, start)

    dates = []
    for i in range(days - 1, -1, -1):
        d = time.strftime("%Y-%m-%d", time.localtime(t - i * day_sec))
        dates.append(d)

    def series(src: dict) -> list[dict]:
        return [{"date": d, "value": int(src.get(d, 0))} for d in dates]

    bot_replies = int(by_sender.get("bot", 0))
    op_replies = int(by_sender.get("operator", 0))
    page_replies = int(by_sender.get("page", 0))
    auto_share = round(100 * bot_replies / msg_out, 1) if msg_out else 0.0

    return {
        "days": days,
        "kpis": {
            "conversations": total_convs,
            "facebook": int(by_channel.get("facebook", 0)),
            "instagram": int(by_channel.get("instagram", 0)),
            "unread": int(unread),
            "new_today": new_today,
            "new_week": new_week,
            "active_week": active_week,
            "messages": msg_total,
            "messages_in": msg_in,
            "messages_out": msg_out,
            "messages_today": msg_today,
            "messages_week": msg_week,
            "bot_replies": bot_replies,
            "operator_replies": op_replies,
            "page_replies": page_replies,
            "failed": failed,
            "mode_bot": mode_bot,
            "mode_human": mode_human,
            "auto_share": auto_share,
            "orders_closed": sales["orders_closed"],
            "orders_recap": sales["orders_recap"],
            "orders_confirmed": sales["orders_confirmed"],
            "crm_added": sales["crm_added"],
            "payments_accepted": sales["payments_accepted"],
            "payment_choices": sales["payment_choices"],
        },
        "charts": {
            "conversations": series(conv_days),
            "messages": series(msg_days),
            "messages_in": series(msg_in_days),
            "messages_out": series(msg_out_days),
        },
        "channels": {
            "facebook": int(by_channel.get("facebook", 0)),
            "instagram": int(by_channel.get("instagram", 0)),
            "messages_facebook": int(channel_msgs.get("facebook", 0)),
            "messages_instagram": int(channel_msgs.get("instagram", 0)),
        },
    }


# ---------- meta connection (editable in admin) ----------

def get_meta_connection() -> dict:
    with conn() as c:
        row = c.execute("SELECT value FROM settings WHERE key='meta_connection'").fetchone()
    if not row:
        return {}
    try:
        data = json.loads(row["value"])
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def save_meta_connection(data: dict) -> None:
    with conn() as c:
        c.execute(
            "INSERT INTO settings(key, value) VALUES('meta_connection', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(data, ensure_ascii=False),),
        )


# ---------- settings ----------

def get_settings() -> dict:
    data = copy.deepcopy(DEFAULT_SETTINGS)
    with conn() as c:
        row = c.execute("SELECT value FROM settings WHERE key='bot'").fetchone()
    if row:
        try:
            saved = json.loads(row["value"])
            data["auto_reply_enabled"] = bool(saved.get("auto_reply_enabled", True))
            data["night_schedule_enabled"] = bool(saved.get("night_schedule_enabled", True))
            data["ai_manager_enabled"] = bool(saved.get("ai_manager_enabled", True))
            saved_agent = saved.get("agent") if isinstance(saved.get("agent"), dict) else {}
            data["agent"].update({k: v for k, v in saved_agent.items() if k in data["agent"] and v is not None})
            for ch in ("facebook", "instagram"):
                if ch in saved.get("channels", {}):
                    data["channels"][ch].update(saved["channels"][ch])
        except (ValueError, TypeError):
            pass
    return data


def save_settings(data: dict) -> None:
    with conn() as c:
        c.execute(
            "INSERT INTO settings(key, value) VALUES('bot', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(data, ensure_ascii=False),),
        )


# ---------- каталог / RAG / чернетки замовлень ----------

def _decode_product(row) -> dict:
    item = dict(row)
    for key in ("sizes", "images"):
        try:
            item[key] = json.loads(item.get(key) or "[]")
        except (ValueError, TypeError):
            item[key] = []
    try:
        item["facts"] = json.loads(item.get("facts") or "{}")
    except (ValueError, TypeError):
        item["facts"] = {}
    if not isinstance(item["facts"], dict):
        item["facts"] = {}
    item["in_stock"] = bool(item.get("in_stock"))
    return item


def _rebuild_catalog_fts(c: sqlite3.Connection) -> None:
    c.execute("DELETE FROM catalog_fts")
    rows = c.execute("SELECT * FROM catalog_products").fetchall()
    for row in rows:
        product = _decode_product(row)
        name, category, fabric, colors, body = _product_fts_fields(product)
        c.execute(
            "INSERT INTO catalog_fts(product_id, name, category, fabric, colors, body) VALUES(?,?,?,?,?,?)",
            (product["id"], name, category, fabric, colors, body),
        )


def _product_fts_fields(product: dict) -> tuple[str, str, str, str, str]:
    facts = product.get("facts") if isinstance(product.get("facts"), dict) else {}
    if isinstance(product.get("facts"), str):
        try:
            facts = json.loads(product["facts"]) or {}
        except (ValueError, TypeError):
            facts = {}
    name = str(product.get("name") or "")
    category = str(product.get("category") or "")
    fabric = str(facts.get("fabric") or "")
    colors = " ".join(str(x) for x in (facts.get("colors") or []))
    sizes = " ".join(
        str(s.get("label") or "")
        for s in (product.get("sizes") or [])
        if isinstance(s, dict)
    )
    body = " ".join(
        part for part in (
            product.get("slug") or "",
            product.get("description") or "",
            str(facts.get("short") or ""),
            str(facts.get("summary") or ""),
            str(facts.get("article") or ""),
            colors,
            fabric,
            sizes,
            " ".join(_search_folds_expand(name)),
        ) if part
    )
    return name, category, fabric, colors, body


def _search_folds_expand(text: str) -> list[str]:
    low = (text or "").lower()
    extra = []
    for src, dst in _SEARCH_FOLDS:
        if src in low or dst in low:
            extra.extend([src, dst])
    return extra


def replace_catalog(products: list[dict]) -> int:
    """Повна заміна каталогу з фіда + перебудова FTS в одній транзакції."""
    ts = now()
    with conn() as c:
        c.execute("DELETE FROM catalog_products")
        c.execute("DELETE FROM catalog_fts")
        for p in products:
            c.execute(
                "INSERT INTO catalog_products(id, slug, name, price, old_price, stock, in_stock, category, sizes, description, url, images, facts, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    p["id"], p.get("slug"), p.get("name"), p.get("price"), p.get("old_price"),
                    p.get("stock"), 1 if p.get("in_stock") else 0, p.get("category"),
                    json.dumps(p.get("sizes") or [], ensure_ascii=False),
                    p.get("description") or "", p.get("url"),
                    json.dumps(p.get("images") or [], ensure_ascii=False),
                    json.dumps(p.get("facts") or {}, ensure_ascii=False), ts,
                ),
            )
            name, category, fabric, colors, body = _product_fts_fields(p)
            c.execute(
                "INSERT INTO catalog_fts(product_id, name, category, fabric, colors, body) VALUES(?,?,?,?,?,?)",
                (p["id"], name, category, fabric, colors, body),
            )
    return len(products)


def set_catalog_sync(
    *,
    products: int | None = None,
    chunks: int | None = None,
    ok: bool = True,
    error: str | None = None,
    touch_time: bool = True,
    source: str | None = None,
) -> None:
    status = catalog_sync_status()
    products_n = products if products is not None else int(status.get("products") or 0)
    chunks_n = chunks if chunks is not None else int(status.get("chunks") or 0)
    synced_at = now() if touch_time else int(status.get("synced_at") or 0)
    src = (source or status.get("source") or "feed")[:40]
    with conn() as c:
        c.execute(
            "INSERT INTO catalog_sync(id, synced_at, products, chunks, ok, error, source) VALUES(1,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET synced_at=excluded.synced_at, products=excluded.products,"
            " chunks=excluded.chunks, ok=excluded.ok, error=excluded.error, source=excluded.source",
            (synced_at, products_n, chunks_n, 1 if ok else 0, (error or "")[:500], src),
        )


def catalog_sync_status() -> dict:
    with conn() as c:
        row = c.execute("SELECT * FROM catalog_sync WHERE id=1").fetchone()
        count = c.execute("SELECT COUNT(*) FROM catalog_products").fetchone()[0]
    if not row:
        return {"synced_at": 0, "products": count, "chunks": 0, "ok": False, "error": None, "age_hours": None}
    data = dict(row)
    synced = int(data.get("synced_at") or 0)
    age = ((now() - synced) / 3600) if synced else None
    return {
        "synced_at": synced,
        "products": int(data.get("products") or count),
        "chunks": int(data.get("chunks") or 0),
        "ok": bool(data.get("ok")),
        "error": data.get("error") or None,
        "source": data.get("source") or None,
        "age_hours": round(age, 2) if age is not None else None,
        "catalog_count": count,
    }


def catalog_is_stale(max_age_hours: int | None = None) -> bool:
    hours = max_age_hours if max_age_hours is not None else getattr(cfg, "catalog_sync_hours", 24)
    status = catalog_sync_status()
    if not status.get("ok") or not status.get("synced_at") or not status.get("catalog_count"):
        return True
    return (now() - int(status["synced_at"])) >= max(1, int(hours)) * 3600


def list_catalog() -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT * FROM catalog_products ORDER BY name").fetchall()
    return [_decode_product(r) for r in rows]


def get_catalog_product(product_id: int) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT * FROM catalog_products WHERE id=?", (product_id,)).fetchone()
    return _decode_product(row) if row else None


def get_catalog_products(ids: list[int]) -> list[dict]:
    clean = []
    for raw in ids:
        try:
            clean.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not clean:
        return []
    placeholders = ",".join("?" for _ in clean)
    with conn() as c:
        rows = c.execute(
            f"SELECT * FROM catalog_products WHERE id IN ({placeholders})",
            clean,
        ).fetchall()
    by_id = {}
    for r in rows:
        item = _decode_product(r)
        by_id[item["id"]] = item
    return [by_id[i] for i in clean if i in by_id]


def _fts_match_query(tokens: list[str]) -> str | None:
    """Безпечний MATCH для FTS5: токени через OR, з префіксом."""
    parts = []
    for token in tokens:
        clean = re.sub(r"[^\w]+", "", token, flags=re.UNICODE)
        if len(clean) < 2:
            continue
        parts.append(f'"{clean}"*')
    if not parts:
        return None
    return " OR ".join(parts)


_SEARCH_STOP = {
    "який", "яка", "яке", "які", "якого", "мене", "мені", "мій", "моя", "моє", "ваш", "ваша",
    "є", "чи", "для", "що", "це", "на", "по", "та", "і", "в", "у", "з", "із", "як", "або",
    "будь", "ласка", "можна", "хочу", "треба", "підкажіть", "підкажи", "добрий", "день",
    "привіт", "вітаю", "будьласка", "товар", "товари", "модель", "моделі",
}


def _search_stem(token: str) -> str:
    for suf in ("ами", "ями", "ого", "ему", "ою", "ею", "ах", "ях", "ів", "їв", "ами", "ий", "ій", "ою"):
        if len(token) - len(suf) >= 4 and token.endswith(suf):
            return token[: -len(suf)]
    if len(token) >= 5 and token[-1] in "аеєиіїйоуюя":
        return token[:-1]
    return token


_SEARCH_FOLDS = (
    ("вольфхарт", "wolfhart"),
    ("софтшелл", "softshell"),
    ("софтшел", "softshell"),
    ("ріпстоп", "ripstop"),
    ("рипстоп", "ripstop"),
    # відмінки моделей (альфу / дельту…) — довші форми першими
    ("браво", "bravo"),
    ("альфою", "alpha"),
    ("альфой", "alpha"),
    ("альфу", "alpha"),
    ("альфи", "alpha"),
    ("альфа", "alpha"),
    ("дельтою", "delta"),
    ("дельтой", "delta"),
    ("дельту", "delta"),
    ("дельти", "delta"),
    ("дельта", "delta"),
    ("зулу", "zulu"),
    ("вольфа", "wolf"),
    ("вольфу", "wolf"),
    ("вольф", "wolf"),
    ("вульф", "wolf"),
)

# Після стемінгу «альф» з «альфу» тощо
_STEM_MODEL = {
    "альф": "alpha",
    "дельт": "delta",
    "брав": "bravo",
    "вольф": "wolf",
    "вульф": "wolf",
    "софтшел": "softshell",
}


def _search_tokens(query: str) -> list[str]:
    raw = (query or "").lower().replace("ё", "е").replace("'", " ")
    for src, dst in _SEARCH_FOLDS:
        raw = raw.replace(src, dst)
    raw = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in raw)
    out = []
    for token in raw.split():
        if token in _SEARCH_STOP or len(token) < 3:
            continue
        stem = _search_stem(token)
        stem = _STEM_MODEL.get(stem, stem)
        stem = _STEM_MODEL.get(token, stem)
        if stem and stem not in out:
            out.append(stem)
    return out


def _score_catalog_product(product: dict, q: str, tokens: list[str]) -> int:
    facts = product.get("facts") or {}
    name = (product.get("name") or "").lower()
    category = (product.get("category") or "").lower()
    fabric = str(facts.get("fabric") or "").lower()
    extra = " ".join([
        product.get("slug") or "",
        product.get("description") or "",
        str(facts.get("short") or ""),
        str(facts.get("summary") or ""),
        " ".join(facts.get("colors") or []),
        str(facts.get("article") or ""),
    ]).lower()
    score = 0
    name_hits = 0
    for token in tokens:
        if token in name:
            score += 6
            name_hits += 1
        elif token in category:
            score += 3
        elif token in fabric:
            score += 4
        elif token in extra:
            score += 1
    if tokens and name_hits == len(tokens):
        score += 8
    if q and q in name:
        score += 10
    if "комплект" in name and "комплект" not in q:
        score -= 7
    # «Альфа» ≠ «Alpha Softshell»; «софтшел» без alpha ≠ штани Alpha Softshell
    q_soft = "softshell" in q or "софтшел" in q or "softshell" in tokens
    q_alpha = "alpha" in tokens
    q_pants = "штан" in q or any(t.startswith("штан") for t in tokens)
    q_jacket = "курт" in q or any(t.startswith("курт") for t in tokens)
    if q_alpha and not q_soft and "softshell" in name:
        score -= 12
    if q_soft and not q_alpha and "alpha" in name and "штан" in name:
        score -= 10
    if q_soft and not q_alpha and "курт" in name and "softshell" in name:
        score += 8
    if q_pants and "штан" in name:
        score += 3
    if q_jacket and "курт" in name:
        score += 3
    if q_jacket and "штан" in name:
        score -= 4
    return score


def search_catalog_text(query: str, limit: int = 8) -> list[dict]:
    """FTS-кандидати + точковий реранг по назві/тканині/аліасах."""
    q = (query or "").strip().lower()
    if not q:
        return []
    tokens = _search_tokens(q)
    if not tokens:
        tokens = [t for t in q.split() if len(t) >= 2][:4]
    if not tokens:
        return []

    candidates: list[dict] = []
    match = _fts_match_query(tokens)
    if match:
        try:
            with conn() as c:
                rows = c.execute(
                    "SELECT product_id FROM catalog_fts WHERE catalog_fts MATCH ? LIMIT ?",
                    (match, max(limit * 8, 40)),
                ).fetchall()
            ids = [int(r["product_id"]) for r in rows]
            candidates = get_catalog_products(ids)
        except sqlite3.Error:
            candidates = []

    if not candidates:
        # Фолбек: повний скан, якщо FTS порожній або ще не збудований.
        candidates = list_catalog()

    scored = []
    for product in candidates:
        score = _score_catalog_product(product, q, tokens)
        if score > 0:
            scored.append((score, (product.get("name") or "").lower(), product))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [p for _, _, p in scored[:limit]]


def replace_chunks(source: str, chunks: list[dict]) -> None:
    """chunks: {ref, text, embedding|None}"""
    ts = now()
    with conn() as c:
        c.execute("DELETE FROM rag_chunks WHERE source=?", (source,))
        for ch in chunks:
            emb = ch.get("embedding")
            c.execute(
                "INSERT INTO rag_chunks(source, ref, text, embedding, updated_at) VALUES(?,?,?,?,?)",
                (source, str(ch["ref"]), ch["text"], json.dumps(emb) if emb else None, ts),
            )


def list_chunks(source: str | None = None, *, embedded_only: bool = False) -> list[dict]:
    sql = "SELECT source, ref, text, embedding FROM rag_chunks WHERE 1=1"
    args: list = []
    if source:
        sql += " AND source=?"
        args.append(source)
    if embedded_only:
        sql += " AND embedding IS NOT NULL AND embedding != '' AND embedding != 'null'"
    with conn() as c:
        rows = c.execute(sql, args).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        raw = item.pop("embedding", None)
        try:
            item["embedding"] = json.loads(raw) if raw else None
        except ValueError:
            item["embedding"] = None
        if embedded_only and not item["embedding"]:
            continue
        out.append(item)
    return out


def _decode_article(row) -> dict:
    item = dict(row)
    try:
        item["tags"] = json.loads(item.get("tags") or "[]")
    except (ValueError, TypeError):
        item["tags"] = []
    return item


def list_knowledge() -> list[dict]:
    with conn() as c:
        rows = c.execute(
            "SELECT id, topic, title, tags, body, origin, updated_at FROM knowledge_articles ORDER BY topic, id"
        ).fetchall()
    return [_decode_article(r) for r in rows]


def upsert_knowledge(articles: list[dict], origin: str = "static") -> int:
    """static/site не затирають ручні правки (origin=manual). static не затирає site."""
    current = {a["id"]: a for a in list_knowledge()}
    ts = now()
    written = 0
    with conn() as c:
        for article in articles:
            prev = current.get(article["id"])
            if prev and prev.get("origin") == "manual" and origin in ("static", "site"):
                continue
            if prev and prev.get("origin") == "site" and origin == "static":
                continue
            c.execute(
                "INSERT INTO knowledge_articles(id, topic, title, tags, body, origin, updated_at)"
                " VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET topic=excluded.topic, title=excluded.title,"
                " tags=excluded.tags, body=excluded.body, origin=excluded.origin, updated_at=excluded.updated_at",
                (
                    article["id"],
                    article.get("topic") or "general",
                    article["title"],
                    json.dumps(article.get("tags") or [], ensure_ascii=False),
                    article["body"],
                    origin,
                    ts,
                ),
            )
            written += 1
        _rebuild_knowledge_fts(c)
    return written


def save_knowledge_article(article: dict, *, origin: str = "manual") -> dict:
    """Створити або оновити одну статтю (ручне редагування з адмінки)."""
    aid = (article.get("id") or "").strip()
    title = (article.get("title") or "").strip()
    body = (article.get("body") or "").strip()
    if not aid or not title or not body:
        raise ValueError("Потрібні id, title і body")
    tags = article.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    topic = (article.get("topic") or "general").strip() or "general"
    upsert_knowledge([{
        "id": aid,
        "topic": topic,
        "title": title,
        "tags": tags,
        "body": body,
    }], origin=origin)
    return get_knowledge(aid) or {}


def delete_knowledge(article_id: str) -> bool:
    aid = (article_id or "").strip()
    if not aid:
        return False
    with conn() as c:
        cur = c.execute("DELETE FROM knowledge_articles WHERE id=?", (aid,))
        if cur.rowcount:
            _rebuild_knowledge_fts(c)
            return True
    return False


def _rebuild_knowledge_fts(c: sqlite3.Connection) -> None:
    c.execute("DELETE FROM knowledge_fts")
    rows = c.execute("SELECT id, title, tags, body FROM knowledge_articles").fetchall()
    for row in rows:
        try:
            tags = json.loads(row["tags"] or "[]")
        except (ValueError, TypeError):
            tags = []
        c.execute(
            "INSERT INTO knowledge_fts(article_id, title, tags, body) VALUES(?,?,?,?)",
            (row["id"], row["title"] or "", " ".join(str(t) for t in tags), row["body"] or ""),
        )


def search_knowledge_ids(query: str, limit: int = 8) -> list[str]:
    tokens = _search_tokens(query)
    if not tokens:
        raw = (query or "").lower().split()
        tokens = [t for t in raw if len(t) >= 3][:5]
    match = _fts_match_query(tokens)
    if not match:
        return []
    try:
        with conn() as c:
            rows = c.execute(
                "SELECT article_id FROM knowledge_fts WHERE knowledge_fts MATCH ? LIMIT ?",
                (match, limit),
            ).fetchall()
        return [str(r["article_id"]) for r in rows]
    except sqlite3.Error:
        return []


def get_knowledge(article_id: str) -> dict | None:
    with conn() as c:
        row = c.execute(
            "SELECT id, topic, title, tags, body, origin, updated_at FROM knowledge_articles WHERE id=?",
            (article_id,),
        ).fetchone()
    return _decode_article(row) if row else None


def get_draft(conversation_id: int) -> dict:
    with conn() as c:
        row = c.execute("SELECT data FROM agent_drafts WHERE conversation_id=?", (conversation_id,)).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["data"]) or {}
    except ValueError:
        return {}


def save_draft(conversation_id: int, data: dict) -> dict:
    with conn() as c:
        c.execute(
            "INSERT INTO agent_drafts(conversation_id, data, updated_at) VALUES(?,?,?)"
            " ON CONFLICT(conversation_id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (conversation_id, json.dumps(data, ensure_ascii=False), now()),
        )
    return data


def get_agent_memory(conversation_id: int) -> dict:
    with conn() as c:
        row = c.execute(
            "SELECT summary, until_id FROM agent_memory WHERE conversation_id=?",
            (conversation_id,),
        ).fetchone()
    if not row:
        return {"summary": "", "until_id": 0}
    return {"summary": row["summary"] or "", "until_id": int(row["until_id"] or 0)}


def save_agent_memory(conversation_id: int, summary: str, until_id: int) -> None:
    with conn() as c:
        c.execute(
            "INSERT INTO agent_memory(conversation_id, summary, until_id, updated_at) VALUES(?,?,?,?)"
            " ON CONFLICT(conversation_id) DO UPDATE SET summary=excluded.summary,"
            " until_id=excluded.until_id, updated_at=excluded.updated_at",
            (conversation_id, (summary or "")[:800], int(until_id or 0), now()),
        )


def log_agent_turn(
    conversation_id: int,
    *,
    model: str = "",
    loops: int = 0,
    tools: list | None = None,
    guardrail: str = "",
    prompt_version: str = "",
    latency_ms: int = 0,
) -> None:
    with conn() as c:
        c.execute(
            "INSERT INTO agent_turns(conversation_id, model, loops, tools_json, guardrail, "
            "prompt_version, latency_ms, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                conversation_id,
                (model or "")[:80],
                int(loops or 0),
                json.dumps(list(tools or []), ensure_ascii=False)[:2000],
                (guardrail or "")[:120],
                (prompt_version or "")[:40],
                int(latency_ms or 0),
                now(),
            ),
        )
