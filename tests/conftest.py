"""Спільні фікстури: без Meta + відкрите вікно + ізольована розмова."""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

# Ізольована БД — не писати Pytest Client у живий inbox.db
_TEST_DB = Path("/tmp/meta-inbox-pytest.db")
os.environ["DB_PATH"] = str(_TEST_DB)

import pytest

from app import db
from app.agent import reply as agent_reply

_ROOT = Path(__file__).resolve().parent.parent
_CATALOG_SRC = next(
    (p for p in (_ROOT / "inbox.db", _ROOT / "data" / "inbox.db") if p.exists()),
    None,
)


def _seed_catalog() -> None:
    db.init_db()
    if not _CATALOG_SRC:
        return
    src = sqlite3.connect(str(_CATALOG_SRC))
    src.row_factory = sqlite3.Row
    try:
        rows = src.execute("SELECT * FROM catalog_products").fetchall()
    except sqlite3.Error:
        rows = []
    src.close()
    if not rows:
        return
    cols = rows[0].keys()
    placeholders = ",".join("?" for _ in cols)
    col_sql = ",".join(cols)
    with db.conn() as c:
        n = c.execute("SELECT count(*) FROM catalog_products").fetchone()[0]
        if n:
            return
        for row in rows:
            c.execute(
                f"INSERT OR REPLACE INTO catalog_products ({col_sql}) VALUES ({placeholders})",
                tuple(row[k] for k in cols),
            )


_seed_catalog()


@pytest.fixture
def dry_conv(monkeypatch):
    """Нова розмова: відповіді бота пишуться в БД, Meta не викликається."""
    monkeypatch.setattr("app.meta.window_status", lambda *_a, **_k: "open")

    async def _fake_send(*_a, **_k):
        return f"dry_mid_{uuid.uuid4().hex[:8]}"

    monkeypatch.setattr("app.meta.send_rich_message", _fake_send)
    monkeypatch.setattr("app.meta.send_text", _fake_send)
    # Не блокувати через «менеджер уже відповів» у тестовій історії
    monkeypatch.setattr(
        "app.automation.page_or_manager_replied_after_inbound",
        lambda *_a, **_k: False,
    )

    # Розуміння ходу в розмовних тестах підміняється окремо; за замовчуванням fallback на код
    async def _no_understand(*_a, **_k):
        from app.understand import _empty
        return _empty()

    monkeypatch.setattr("app.understand.understand_turn", _no_understand)

    # Розмовні тести мають ловити дірки в детермінованих гілках, не ходити в OpenAI
    async def _no_llm(*_a, **_k):
        raise AssertionError(
            "agent.reply дійшов до LLM — бракує детермінованої гілки для цього повідомлення"
        )

    monkeypatch.setattr(
        "openai.AsyncOpenAI",
        lambda *_a, **_k: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=_no_llm))
        ),
    )

    # Локальний каталог — без CRM/сайту (інакше тести висять на мережі)
    async def _local_stock(pid, size=None, qty=1):
        from app import inventory as inv

        local = inv._local_size_stock(int(pid), size, qty) or {
            "ok": False,
            "can_order": False,
            "product_id": pid,
        }
        local["verified"] = True
        return local

    monkeypatch.setattr("app.inventory.check_stock", _local_stock)
    monkeypatch.setattr("app.shop.check_stock", _local_stock)

    ext = f"pytest_{uuid.uuid4().hex[:12]}"
    conv, _ = db.upsert_conversation("instagram", ext)
    cid = conv["id"]
    db.set_mode(cid, "bot")
    db.save_draft(cid, {})
    with db.conn() as c:
        c.execute(
            "UPDATE conversations SET name=?, last_user_message_at=? WHERE id=?",
            ("Pytest Client", int(time.time()), cid),
        )

    async def turn(text: str) -> dict:
        db.add_message(cid, "in", "user", text)
        db.refresh_last_user_message_at(cid)
        hist = db.list_messages(cid, limit=50)
        fresh = db.get_conversation(cid) or conv
        result = await agent_reply(fresh, text, hist)
        return result if isinstance(result, dict) else {"result": result}

    def bot_texts(*, last: int = 6) -> list[str]:
        msgs = db.list_messages(cid, limit=40)
        outs = [
            (m.get("text") or "").strip()
            for m in msgs
            if m.get("direction") == "out" and (m.get("sender") or "") == "bot"
        ]
        return outs[-last:]

    def last_bot() -> str:
        texts = bot_texts(last=1)
        return texts[-1] if texts else ""

    def draft() -> dict:
        return db.get_draft(cid)

    return SimpleNamespace(
        id=cid,
        turn=turn,
        bot_texts=bot_texts,
        last_bot=last_bot,
        draft=draft,
        conv=lambda: db.get_conversation(cid),
    )
