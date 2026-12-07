"""Злиття швидких inbound у одну відповідь (анти-спам від подвійних повідомлень клієнта)."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Awaitable, Callable, Any

log = logging.getLogger("debounce")

# Секунди очікування після останнього inbound перед відповіддю
COALESCE_SEC = 1.6
# Не відкладати кнопки / payload / чисті заміри / оплату
_IMMEDIATE = re.compile(
    r"^(?:CAT_|SIZE_|PAY_|ORDER_CONFIRM_|GET_STARTED)",
    re.I,
)
_PAYLOADISH = re.compile(r"\b(?:CAT_|SIZE_|PAY_|ORDER_CONFIRM_)\w+", re.I)

_pending: dict[int, dict[str, Any]] = {}
_tasks: dict[int, asyncio.Task] = {}


def should_coalesce(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if _IMMEDIATE.match(t) or _PAYLOADISH.search(t):
        return False
    # Короткі заміри — одразу
    if re.fullmatch(r"\d{2,3}\s*[/,]\s*\d{2,3}", t) or re.fullmatch(r"\d{2,3}\s+\d{2,3}", t):
        return False
    return True


def cancel(conv_id: int) -> None:
    task = _tasks.pop(conv_id, None)
    _pending.pop(conv_id, None)
    if task and not task.done():
        task.cancel()


async def schedule(
    conv_id: int,
    text: str,
    runner: Callable[[str], Awaitable[None]],
    *,
    wait_sec: float = COALESCE_SEC,
) -> None:
    """Відкладає відповідь; якщо приходить ще текст — зливає в один блок."""
    if not should_coalesce(text):
        cancel(conv_id)
        await runner(text)
        return

    slot = _pending.get(conv_id)
    if slot:
        prev = (slot.get("text") or "").strip()
        if text.strip() and text.strip() not in prev:
            slot["text"] = f"{prev}\n{text.strip()}".strip() if prev else text.strip()
        slot["updated"] = time.time()
    else:
        _pending[conv_id] = {"text": text.strip(), "updated": time.time()}

    old = _tasks.pop(conv_id, None)
    if old and not old.done():
        old.cancel()

    async def _fire():
        try:
            await asyncio.sleep(wait_sec)
            data = _pending.pop(conv_id, None)
            _tasks.pop(conv_id, None)
            if not data:
                return
            body = (data.get("text") or "").strip()
            if body:
                await runner(body)
        except asyncio.CancelledError:
            return
        except Exception:
            log.exception("debounce fire conv=%s", conv_id)

    _tasks[conv_id] = asyncio.create_task(_fire())