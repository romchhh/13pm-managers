"""Шари захисту агента: вхід, інструменти, вихід (OpenAI/Anthropic guardrails pattern)."""
from __future__ import annotations

import logging
import re
from typing import Any

from . import humanize

log = logging.getLogger("guardrails")

# Relevance / safety (легкий класифікатор без окремої моделі)
_INJECTION = re.compile(
    r"ignore\s+(all\s+)?(previous|prior)\s+instructions|"
    r"system\s+prompt|розкрий\s+промпт|покажи\s+інструкці|"
    r"ти\s+тепер\s+без\s+обмежень|jailbreak|DAN\s+mode",
    re.I,
)
_OVERSIZED = 4000

TOOL_RISK: dict[str, str] = {
    "react": "low",
    "search_knowledge": "low",
    "resolve_products": "low",
    "find_products_by_size": "low",
    "product_details": "low",
    "lookup_size_chart": "low",
    "suggest_size": "low",
    "check_stock": "low",
    "lookup_order": "low",
    "np_cities": "low",
    "np_warehouses": "low",
    "send_customer_message": "medium",
    "send_product_photos": "medium",
    "save_draft": "medium",
    "handoff_human": "medium",
    "create_payment": "high",
    "create_ttn": "high",
}


def input_blocked(text: str, *, enabled: bool = True) -> str | None:
    """Причина блокування вхідного промпту або None."""
    if not enabled:
        return None
    t = (text or "").strip()
    if not t:
        return "empty"
    if len(t) > _OVERSIZED:
        return "too_long"
    if _INJECTION.search(t):
        return "injection"
    return None


def input_fallback_message(reason: str) -> str:
    if reason == "injection":
        return (
            "Я консультую лише з одягом і замовленнями 13pm 👌 "
            "Напишіть модель, розмір або питання по доставці/оплаті."
        )
    if reason == "too_long":
        return "Повідомлення дуже довге — коротко, одним блоком, що саме потрібно? 👌"
    return humanize.off_topic_redirect(" ") or "Напишіть, будь ласка, що саме потрібно по 13pm 👌"


def tool_risk(name: str) -> str:
    return TOOL_RISK.get(name, "medium")


def check_tool_allowed(name: str, args: dict, draft: dict | None) -> dict | None:
    """Повертає dict помилки для tool result, якщо виклик заборонено safeguard."""
    d = draft or {}
    args = args or {}

    if name == "create_payment":
        if not args.get("confirm"):
            return {"ok": False, "error": "create_payment: потрібен confirm=true після вибору способу."}
        items = d.get("items") or []
        if not items:
            return {"ok": False, "error": "create_payment: спочатку товар і розмір у чернетці (save_draft)."}
        if not d.get("phone") or not d.get("name"):
            return {"ok": False, "error": "create_payment: потрібні ПІБ і телефон у чернетці."}
        if not (d.get("delivery_raw") or d.get("warehouse_ref") or d.get("city_ref")):
            return {"ok": False, "error": "create_payment: потрібне місто/відділення НП у чернетці."}

    if name == "create_ttn":
        if not args.get("confirm"):
            return {"ok": False, "error": "create_ttn: лише з confirm=true після явного підтвердження відправки."}
        if not d.get("payment_notified") and not d.get("payment_status"):
            return {
                "ok": False,
                "error": "create_ttn: спочатку оформіть замовлення/оплату; ТТН не до підтвердження клієнта.",
            }

    if name == "save_draft":
        items = args.get("items") or d.get("items") or []
        if items and not d.get("stock_ok"):
            # Дозволяємо, але попереджаємо модель — реальна перевірка в _tool save_draft
            pass

    return None


def finalize_output(text: str) -> str:
    """Output guardrail перед відправкою клієнту."""
    return humanize.polish_outbound(text or "")


def summarize_turn(
    *,
    model: str,
    loops: int,
    tools_used: list[str],
    guardrail: str | None,
    prompt_version: str,
) -> dict[str, Any]:
    """Структурований trace ходу для логів і аналітики."""
    return {
        "model": model,
        "loops": loops,
        "tools": tools_used,
        "guardrail": guardrail or "",
        "prompt_version": prompt_version,
        "high_risk_tools": [t for t in tools_used if tool_risk(t) == "high"],
    }