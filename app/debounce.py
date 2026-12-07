"""Затримка + злиття швидких inbound перед відповіддю бота.

Meta Ads / icebreaker часто шлють 2–3 події підряд; миттєва відповідь
дає race з вікном 24h і дублі. Чекаємо 10–15 с після останнього inbound.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger("debounce")

REPLY_DELAY_MIN_SEC = 10.0
REPLY_DELAY_MAX_SEC = 15.0

_pending: dict[int, dict[str, Any]] = {}
_tasks: dict[int, asyncio.Task] = {}


def reply_delay_sec() -> float:
    return random.uniform(REPLY_DELAY_MIN_SEC, REPLY_DELAY_MAX_SEC)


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
    wait_sec: float | None = None,
) -> None:
    """Завжди відкладає відповідь 10–15 с; нові inbound зливає в один текст."""
    body = (text or "").strip()
    if not body:
        return

    slot = _pending.get(conv_id)
    if slot:
        prev = (slot.get("text") or "").strip()
        if body and body not in prev:
            slot["text"] = f"{prev}\n{body}".strip() if prev else body
        slot["updated"] = time.time()
    else:
        _pending[conv_id] = {"text": body, "updated": time.time()}

    old = _tasks.pop(conv_id, None)
    if old and not old.done():
        old.cancel()

    delay = wait_sec if wait_sec is not None else reply_delay_sec()

    async def _fire():
        try:
            log.info("debounce wait %.1fs conv=%s", delay, conv_id)
            await asyncio.sleep(delay)
            data = _pending.pop(conv_id, None)
            _tasks.pop(conv_id, None)
            if not data:
                return
            merged = (data.get("text") or "").strip()
            if merged:
                await runner(merged)
        except asyncio.CancelledError:
            return
        except Exception:
            log.exception("debounce fire conv=%s", conv_id)

    _tasks[conv_id] = asyncio.create_task(_fire())
