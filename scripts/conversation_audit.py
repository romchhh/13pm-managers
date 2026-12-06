#!/usr/bin/env python3
"""Швидкий аудит переписок у data/inbox.db — дублі CTA, спам page, боти без відповіді."""
from __future__ import annotations

import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "inbox.db"

_MEASURES = re.compile(r"зріст.{0,40}ваг", re.I)
_PAY = re.compile(r"спосіб\s+оплат", re.I)


def main() -> int:
    if not DB.exists():
        print(f"Немає БД: {DB}", file=sys.stderr)
        return 1
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    print("=== Топ повторюваних outbound (≥4 рази) ===")
    phrases: Counter[str] = Counter()
    for (text,) in c.execute(
        "select text from messages where direction='out' and length(text)>15"
    ):
        t = re.sub(r"\s+", " ", (text or "").strip())[:100]
        if t:
            phrases[t] += 1
    for t, n in phrases.most_common(30):
        if n >= 4:
            print(f"{n:3} {t}")

    print("\n=== Діалоги: підряд size-ask / pay (page+bot) ===")
    for row in c.execute(
        "select id from conversations order by last_message_at desc limit 80"
    ):
        cid = row["id"]
        msgs = c.execute(
            "select direction,sender,text,created_at from messages "
            "where conversation_id=? order by id",
            (cid,),
        ).fetchall()
        prev_kind = None
        hits = 0
        for m in msgs:
            if m["direction"] != "out":
                continue
            body = m["text"] or ""
            kind = None
            if _MEASURES.search(body):
                kind = "size"
            elif _PAY.search(body):
                kind = "pay"
            if kind and kind == prev_kind:
                hits += 1
            prev_kind = kind
        if hits >= 2:
            ins = sum(1 for m in msgs if m["direction"] == "in")
            print(f"conv {cid}: {hits} підряд дублі CTA, inbound={ins}")

    print("\n=== Останні failed bot ===")
    for m in c.execute(
        "select conversation_id, substr(text,1,80), error from messages "
        "where sender='bot' and status='failed' order by id desc limit 8"
    ):
        print(m[0], m[1], "|", (m[2] or "")[:70])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())