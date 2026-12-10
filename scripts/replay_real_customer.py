#!/usr/bin/env python3
"""Replay real customer threads; flag silence on size/order asks."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import sqlite3
import sys
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

shutil.copy(os.path.join(ROOT, "data/inbox.db"), "/tmp/meta-inbox-replay-real3.db")
os.environ["DRY_RUN"] = "true"
os.environ["DB_PATH"] = "/tmp/meta-inbox-replay-real3.db"

from app import db  # noqa: E402
from app.agent import reply as agent_reply  # noqa: E402

FOCUS = [715, 874, 857, 815, 872, 897, 830, 679, 972, 885, 858, 910, 990, 996]
src = sqlite3.connect(os.path.join(ROOT, "data/inbox.db"))
src.row_factory = sqlite3.Row


def load_thread(cid: int):
    return list(
        src.execute(
            "SELECT direction, sender, text, created_at FROM messages "
            "WHERE conversation_id=? ORDER BY created_at, id",
            (cid,),
        )
    )


def no_leak(t: str) -> bool:
    low = (t or "").lower()
    if "менеджер" in low:
        return False
    if re.search(r"(?<![а-яіїєґa-z])бот(?![а-яіїєґa-z])", low):
        return False
    return True


def sizing_complete(ut: str) -> bool:
    return bool(
        re.search(
            r"(зріст|рост).{0,8}\d{2,3}.{0,20}(ваг|вес).{0,8}\d{2,3}"
            r"|^\d{2,3}\s*[,/]?\s*\d{2,3}\b"
            r"|\d{2,3}\s*см.{0,12}\d{2,3}",
            ut,
        )
    )


def heavy(ut: str) -> bool:
    return bool(
        re.search(
            r"ваг[аи]?\s*:?\s*1[2-9]\d|вес\s*:?\s*1[2-9]\d|"
            r"1[89]\d.{0,12}(ваг|вес).{0,8}1[2-9]\d|(ваг|вес).{0,8}1[2-9]\d",
            ut,
        )
    )


def expects_reply(ut: str) -> bool:
    if re.search(
        r"чат було створено|this chat was created|ответил\(-а\) на объявлен|"
        r"прокоментував ваш допис|не побачить його",
        ut,
        re.I,
    ):
        return False
    return bool(
        re.search(
            r"допомо(жи|жіть).{0,24}розмір|як підібрати|чи є мій розмір|"
            r"хочу замовити|яка вартіст|яка цін|скок\w*\s*скид|скидк|"
            r"знижк|\d{2}\s*розмір|розмір\s*\d{2}|[5-7]\s*[xх]?[lлхі]|"
            r"зріст\s*\d|рост\s*\d|вага\s*\d|фото бушлат|яка ціна",
            ut,
            re.I,
        )
    )


async def replay(cid: int, max_user_turns: int = 7):
    msgs = load_thread(cid)
    meta = src.execute(
        "SELECT username,name,channel FROM conversations WHERE id=?", (cid,)
    ).fetchone()
    label = (meta["username"] or meta["name"] or str(cid))[:40]
    c, _ = db.upsert_conversation("instagram", f"real3-{cid}-{uuid.uuid4().hex[:6]}")
    db.set_mode(c["id"], "bot")
    db.save_draft(c["id"], {})

    print("\n" + "=" * 72, flush=True)
    print(f"REPLAY {cid} @{label}", flush=True)
    issues: list[str] = []
    events: list[tuple[str, str]] = []
    for m in msgs:
        if m["direction"] == "out" and m["sender"] == "bot":
            continue
        if m["direction"] == "out" and m["sender"] in ("page", "operator"):
            t = (m["text"] or "").strip()
            if t:
                events.append(("page", t))
        elif m["direction"] == "in":
            t = (m["text"] or "").strip()
            if t:
                events.append(("user", t))

    user_n = 0
    base = int(time.time()) - 600
    tick = 0
    for kind, text in events:
        tick += 1
        ts = base + tick * 5
        if kind == "page":
            db.add_message(c["id"], "out", "page", text[:1800], ts=ts)
            continue
        user_n += 1
        if user_n > max_user_turns:
            break
        db.add_message(c["id"], "in", "user", text, ts=ts)
        with db.conn() as cx:
            cx.execute(
                "UPDATE conversations SET last_user_message_at=? WHERE id=?",
                (ts, c["id"]),
            )
        hist = db.list_messages(c["id"], limit=40)
        before = {x["id"] for x in hist if x["direction"] == "out"}
        try:
            await agent_reply(db.get_conversation(c["id"]), text, hist)
        except Exception as e:
            issues.append(f"t{user_n} EXC {e}")
            print(f"  U: {text[:130].replace(chr(10), ' | ')}", flush=True)
            print(f"  B: EXC {e}", flush=True)
            continue
        new = []
        for x in db.list_messages(c["id"], limit=40):
            if x["direction"] != "out" or x["id"] in before:
                continue
            body = (x.get("text") or "").replace("\n", " | ").strip()
            if not body and (x.get("attachments") or []):
                body = "[фото]"
            if body:
                new.append(body)
        bot_r = " || ".join(new) if new else "(мовчить)"
        print(f"  U: {text[:130].replace(chr(10), ' | ')}", flush=True)
        print(f"  B: {bot_r[:240]}", flush=True)
        low = bot_r.lower()
        ut = text.lower()
        d = db.get_draft(c["id"])
        if not no_leak(bot_r):
            issues.append(f"t{user_n} leak")
        if bot_r == "(мовчить)" and expects_reply(ut):
            issues.append(f"t{user_n} silent on ask")
        if re.search(r"дорого|без скидк|не интерес|пенсі", ut) and re.search(
            r"піб|бажаєте замовити|оформлю", low
        ):
            issues.append(f"t{user_n} sell after decline")
        if re.search(r"повідомт|чекатиму|пізніше|зарплат", ut) and re.search(
            r"бажаєте|піб|зріст і ваг", low
        ):
            issues.append(f"t{user_n} sell after wait")
        if re.search(r"фото|скинь фото|можна фото", ut) and "напишіть зріст" in low:
            issues.append(f"t{user_n} photo→height")
        if sizing_complete(ut) and "напишіть зріст" in low:
            issues.append(f"t{user_n} measures→height again")
        if d.get("fit_size") == "S" and heavy(ut):
            issues.append(f"t{user_n} heavy→S")
        if "до речі" in low:
            issues.append(f"t{user_n} cross-sell")
        if re.search(r"цін|вартіст|сколько|цена", ut) and "напишіть зріст" in low and "грн" not in low:
            issues.append(f"t{user_n} price→height only")
        if (
            re.search(r"alpha|альф", ut)
            and "softshell" not in ut
            and "softshell" in (d.get("interest_product_name") or "").lower()
            and "softshell" in low
        ):
            issues.append(f"t{user_n} alpha→softshell")
        if re.search(r"\d{2}\s*розмір|розмір\s*\d{2}|[5-7]\s*[xх]?[lлхі]", ut) and re.search(
            r"напишіть ваш розмір літерою|s, m, l", low
        ):
            issues.append(f"t{user_n} big-size→letter ask")
        if re.search(r"дякую", ut) and re.search(r"розмір|є\s*\?", ut) and "дякую вам" in low and "4xl" not in low:
            issues.append(f"t{user_n} thanks swallowed question")

    if issues:
        print("  ISSUES:", flush=True)
        for it in issues:
            print(f"   - {it}", flush=True)
    else:
        print("  OK", flush=True)
    return issues


async def main():
    bad: dict[int, list[str]] = {}
    for cid in FOCUS:
        try:
            iss = await replay(cid)
            if iss:
                bad[cid] = iss
        except Exception as e:
            bad[cid] = [f"fatal {e}"]
            print("FATAL", cid, e, flush=True)
    print("\n" + "#" * 72, flush=True)
    print(f"CLEAN {len(FOCUS) - len(bad)} / ISSUES {len(bad)}", flush=True)
    for cid, iss in bad.items():
        print(f"conv {cid}:", flush=True)
        for x in iss:
            print(f"  {x}", flush=True)
    return len(bad)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
