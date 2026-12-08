"""Нічний розклад бота за Києвом: увімкнути о 23:00, вимкнути о 08:00."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import db

log = logging.getLogger("bot_schedule")
KYIV = ZoneInfo("Europe/Kyiv")

# Вікно роботи бота за розкладом: [ON_HOUR, OFF_HOUR)
ON_HOUR = 23
OFF_HOUR = 8


def bot_should_be_on(moment: datetime | None = None) -> bool:
    """True у нічному вікні 23:00–08:00 (Київ)."""
    moment = moment or datetime.now(KYIV)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=KYIV)
    else:
        moment = moment.astimezone(KYIV)
    h = moment.hour
    if ON_HOUR > OFF_HOUR:
        return h >= ON_HOUR or h < OFF_HOUR
    return ON_HOUR <= h < OFF_HOUR


def seconds_until_next_flip(moment: datetime | None = None) -> float:
    moment = moment or datetime.now(KYIV)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=KYIV)
    else:
        moment = moment.astimezone(KYIV)
    today = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    candidates = [
        today + timedelta(hours=ON_HOUR),
        today + timedelta(hours=OFF_HOUR),
        today + timedelta(days=1, hours=ON_HOUR),
        today + timedelta(days=1, hours=OFF_HOUR),
    ]
    future = [t for t in candidates if t > moment]
    if not future:
        return 3600.0
    return max(1.0, (min(future) - moment).total_seconds())


def apply_schedule(*, force: bool = False) -> dict | None:
    """Підлаштувати auto_reply_enabled під нічне вікно, якщо розклад увімкнено."""
    settings = db.get_settings()
    if not settings.get("night_schedule_enabled", True) and not force:
        return None
    want = bot_should_be_on()
    cur = bool(settings.get("auto_reply_enabled", True))
    if cur == want:
        return None
    settings["auto_reply_enabled"] = want
    db.save_settings(settings)
    log.info(
        "Нічний розклад (Київ): бот %s (23:00→увімк / 08:00→вимк)",
        "УВІМКНЕНО" if want else "ВИМКНЕНО",
    )
    return settings


async def schedule_loop(on_change=None) -> None:
    """Фоновий цикл: вирівняти стан на старті і лише на межі 23:00 / 08:00."""
    await asyncio.sleep(2)
    try:
        changed = apply_schedule()
        if changed is not None and on_change:
            on_change(changed)
    except Exception:
        log.exception("bot schedule boot")
    while True:
        wait = seconds_until_next_flip()
        # не частіше ніж раз на хвилину; без годинного re-apply, щоб ручний тумблер тримався до наступної межі
        await asyncio.sleep(max(60.0, wait + 0.8))
        try:
            changed = apply_schedule()
            if changed is not None and on_change:
                on_change(changed)
        except Exception:
            log.exception("bot schedule tick")
