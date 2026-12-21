#!/usr/bin/env python3
"""Dry-run дивних сценаріїв → текстовий транскрипт переписки."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "logs" / "weird_scenarios_transcript.txt"
_TEST_DB = Path("/tmp/meta-inbox-weird-scenarios.db")
os.environ["DB_PATH"] = str(_TEST_DB)
if _TEST_DB.exists():
    _TEST_DB.unlink()

from app import db  # noqa: E402
from app.agent import reply as agent_reply  # noqa: E402
from app.understand import normalize_understood, _empty  # noqa: E402


def _seed_catalog() -> None:
    db.init_db()
    src_path = next(
        (p for p in (ROOT / "inbox.db", ROOT / "data" / "inbox.db") if p.exists()),
        None,
    )
    if not src_path:
        return
    src = sqlite3.connect(str(src_path))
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
        if c.execute("SELECT count(*) FROM catalog_products").fetchone()[0]:
            return
        for row in rows:
            c.execute(
                f"INSERT OR REPLACE INTO catalog_products ({col_sql}) VALUES ({placeholders})",
                tuple(row[k] for k in cols),
            )


_seed_catalog()


MGR_OOR = (
    "Вітаємо, зараз відшиваємо максимум 4-5ХЛ\n"
    "Індивідуально відшиваємо тільки під ОПТ"
)


class DryConv:
    def __init__(self, *, understand=None):
        self._understand = understand
        self._patch()
        ext = f"weird_{uuid.uuid4().hex[:10]}"
        conv, _ = db.upsert_conversation("instagram", ext)
        self.id = conv["id"]
        self._base = conv
        db.set_mode(self.id, "bot")
        db.save_draft(self.id, {})
        with db.conn() as c:
            c.execute(
                "UPDATE conversations SET name=?, last_user_message_at=? WHERE id=?",
                ("Weird Scenario", int(time.time()), self.id),
            )

    def _patch(self) -> None:
        import app.meta as meta
        import app.automation as automation
        import app.understand as understand
        import app.inventory as inventory
        import app.shop as shop
        import openai

        meta.window_status = lambda *_a, **_k: "open"

        async def _fake_send(*_a, **_k):
            return f"dry_mid_{uuid.uuid4().hex[:8]}"

        meta.send_rich_message = _fake_send
        meta.send_text = _fake_send
        automation.page_or_manager_replied_after_inbound = lambda *_a, **_k: False

        async def _und(text, history=None, draft=None):
            if self._understand:
                return await self._understand(text, history, draft)
            return _empty()

        understand.understand_turn = _und

        async def _no_llm(*_a, **_k):
            raise AssertionError(f"LLM fallback for: {(_a[0] if _a else '')!r}")

        openai.AsyncOpenAI = lambda *_a, **_k: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=_no_llm))
        )

        async def _local_stock(pid, size=None, qty=1):
            local = inventory._local_size_stock(int(pid), size, qty) or {
                "ok": False,
                "can_order": False,
                "product_id": pid,
            }
            local["verified"] = True
            return local

        inventory.check_stock = _local_stock
        shop.check_stock = _local_stock

    def add_out(self, text: str, sender: str = "page") -> None:
        db.add_message(self.id, "out", sender, text)

    async def turn(self, text: str) -> None:
        db.add_message(self.id, "in", "user", text)
        db.refresh_last_user_message_at(self.id)
        hist = db.list_messages(self.id, limit=50)
        fresh = db.get_conversation(self.id) or self._base
        try:
            await agent_reply(fresh, text, hist)
        except AssertionError as e:
            db.add_message(self.id, "out", "bot", f"[DRY FAIL: {e}]")

    def transcript(self) -> list[tuple[str, str]]:
        rows = []
        for m in db.list_messages(self.id, limit=80):
            who = {
                ("in", "user"): "КЛІЄНТ",
                ("out", "bot"): "БОТ",
                ("out", "page"): "МЕНЕДЖЕР",
                ("out", "manager"): "МЕНЕДЖЕР",
            }.get((m.get("direction"), m.get("sender") or ""), "?")
            rows.append((who, (m.get("text") or "").strip()))
        return rows


def _fmt(title: str, note: str, rows: list[tuple[str, str]], draft: dict) -> str:
    lines = [
        "=" * 72,
        title,
        f"нотатка: {note}",
        "-" * 72,
    ]
    if not rows:
        lines.append("(порожньо)")
    for who, text in rows:
        body = text or "(тиша / без тексту)"
        for i, part in enumerate(body.split("\n")):
            prefix = f"{who}:" if i == 0 else " " * (len(who) + 1)
            lines.append(f"{prefix} {part}")
        lines.append("")
    pause = draft.get("pause_sales")
    oor = draft.get("out_of_range_notified")
    fit = draft.get("fit_size")
    lines.append(
        f"[draft] pause_sales={pause} oor={oor} fit_size={fit}"
    )
    lines.append("")
    return "\n".join(lines)


async def _ai_later(*_a, **_k):
    return normalize_understood({"intent": "later", "reply_needed": True})


async def _ai_thanks(*_a, **_k):
    return normalize_understood({"intent": "thanks", "reply_needed": True})


async def _ai_price(*_a, **_k):
    return normalize_understood({
        "intent": "price",
        "product_query": "BRAVO",
        "reply_needed": True,
    })


async def _ai_size_down(text, history=None, draft=None):
    t = (text or "").lower()
    if "больш" in t or "велик" in t or "большая" in t:
        return normalize_understood({
            "intent": "size_down",
            "size": "XL",
            "reply_needed": True,
        })
    return _empty()


async def run() -> str:
    blocks: list[str] = [
        "WEIRD SCENARIOS — dry-run переписки (без Meta / без живого LLM)",
        f"згенеровано: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]

    # 1) класичний бред: notify-me, але AI каже later
    c = DryConv(understand=_ai_later)
    c.add_out(MGR_OOR)
    await c.turn("Дякую за інформацію. Якщо щось зміниться, повідомте мене будь ласка 🙏🏼")
    await c.turn("Дякую")
    await c.turn("Добре 👌")
    blocks.append(_fmt(
        "1) Після ліміту розміру: «повідомте» + подяки (AI помилково = later)",
        "очікуємо waitlist один раз, далі тиша; ніколи «коли будете готові»",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 2) AI thanks на notify
    c = DryConv(understand=_ai_thanks)
    c.add_out(MGR_OOR)
    await c.turn("напишіть як зʼявиться більший")
    blocks.append(_fmt(
        "2) «напишіть як зʼявиться» при AI=thanks",
        "має бути waitlist, не soft_ack",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 3) справжній later посеред продажу
    c = DryConv()
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ]')
    await c.turn("Подумаю і напишу пізніше")
    blocks.append(_fmt(
        "3) Справжній later: «подумаю»",
        "короткий ack_soft, pause_sales",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 4) змішане: «не цікаво» + ціна
    c = DryConv(understand=_ai_price)
    await c.turn("не цікаво, яка ціна у BRAVO?")
    blocks.append(_fmt(
        "4) Mixed: decline-слова + питання ціни (AI=price)",
        "відповідь з грн, не шаблон «без знижки»",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 5) XL буде великий
    c = DryConv(understand=_ai_size_down)
    await c.turn('Допоможіть підібрати розмір\nФлісова кофта ZULU [ olive ]')
    await c.turn("178/90")
    # підставляємо fit якщо парсер дав розмір
    d = db.get_draft(c.id)
    if not d.get("fit_size"):
        d["fit_size"] = "XL"
        db.save_draft(c.id, d)
    await c.turn("Xl думаю будет большая")
    blocks.append(_fmt(
        "5) Size feedback: «XL будет большая» (AI=size_down)",
        "зсув вниз, не підтвердження XL",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 6) стікер/ок після OOR
    c = DryConv(understand=_ai_later)
    c.add_out(MGR_OOR)
    d = db.get_draft(c.id)
    d["out_of_range_notified"] = True
    d["pause_sales"] = True
    db.save_draft(c.id, d)
    await c.turn("👍")
    await c.turn("Ок")
    blocks.append(_fmt(
        "6) Пасив після OOR: 👍 і «Ок» (AI=later)",
        "тиша, без reopen sales",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 7) hostile
    c = DryConv()
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ]')
    await c.turn("🖕")
    await c.turn("ще тут?")
    blocks.append(_fmt(
        "7) Hostile + ще одне повідомлення",
        "одна коротка відповідь, далі тиша",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 8) порівняння криво сформульоване
    c = DryConv()
    await c.turn("а шо там альфа і браво різниця яка")
    blocks.append(_fmt(
        "8) Криве порівняння ALPHA / BRAVO",
        "має відповісти по різниці, не мовчати",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 9) notify без OOR-контексту менеджера, лише слова
    c = DryConv(understand=_ai_later)
    await c.turn("Ок тоді очікую на чорну")
    blocks.append(_fmt(
        "9) Waitlist кольору при AI=later",
        "waitlist-фраза, не «коли будете готові»",
        c.transcript(),
        db.get_draft(c.id),
    ))

    # 10) ланцюг: OOR → notify → дякую → «коли?»
    c = DryConv(understand=_ai_later)
    c.add_out(MGR_OOR)
    await c.turn("Дякую за інформацію. Якщо щось зміниться, повідомте мене будь ласка")
    await c.turn("Дякую")
    await c.turn("Добре 👌 Напишіть, коли будете готові — на звʼязку.")
    blocks.append(_fmt(
        "10) Клієнт цитує старий бот-бред після waitlist",
        "після pause — тиша / soft, не новий sales-цикл",
        c.transcript(),
        db.get_draft(c.id),
    ))

    text = "\n".join(blocks)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    return text


if __name__ == "__main__":
    result = asyncio.run(run())
    print(result)
    print(f"\n→ записано: {OUT}")
