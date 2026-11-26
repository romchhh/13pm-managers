"""Базовий агент: прості заготовлені відповіді за ключовими словами.

Щоб зробити з нього справжнього AI-агента — перевизнач `generate()` і виклич там LLM
(наприклад, Claude API), використовуючи `history` як контекст. Решта (вебхуки, відправка,
режим «бот / людина») працюватиме без змін.
"""
import re
import time


def _words(text: str) -> list[str]:
    return re.findall(r"[\w'’]+", text.lower())


def _matches(keyword: str, text_lower: str, words: list[str]) -> bool:
    kw = keyword.strip().lower()
    if not kw:
        return False
    if " " in kw:                      # фраза — шукаємо як підрядок
        return kw in text_lower
    if len(kw) < 4:                    # короткі слова ("hi") — тільки точний збіг
        return kw in words
    return any(w.startswith(kw) for w in words)   # "ціна" ловить "ціну", "цінами"


class BaseAgent:
    channel = ""

    async def generate(self, text: str, *, history: list[dict], conv: dict) -> str | None:
        """Місце для підключення LLM. За замовчуванням — нічого (використовується rule-based)."""
        return None

    async def reply(self, text: str, cfg: dict, *, conv: dict, is_first: bool,
                    last_bot_ts: int, history: list[dict]) -> str | None:
        text_lower = text.lower()
        words = _words(text)

        for rule in cfg.get("rules", []):
            if any(_matches(k, text_lower, words) for k in rule.get("keywords", [])):
                return rule["reply"]

        ai = await self.generate(text, history=history, conv=conv)
        if ai:
            return ai

        if is_first:
            return cfg.get("welcome") or None

        cooldown = int(cfg.get("fallback_cooldown_min", 10)) * 60
        if cfg.get("fallback") and time.time() - last_bot_ts >= cooldown:
            return cfg["fallback"]
        return None
