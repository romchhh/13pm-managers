"""Підбір інструментів за стадією воронки — менше tool surface на хід (OpenAI <20, Anthropic high-signal)."""
from __future__ import annotations

from . import retail

# Завжди доступні
_CORE = frozenset({
    "send_customer_message",
    "handoff_human",
    "search_knowledge",
    "react",
})

_STAGE_EXTRA: dict[str, frozenset[str]] = {
    retail.STAGE_DISCOVER: frozenset({
        "resolve_products",
        "find_products_by_size",
        "suggest_size",
        "lookup_size_chart",
        "send_product_photos",
        "product_details",
        "check_stock",
    }),
    retail.STAGE_FIT: frozenset({
        "resolve_products",
        "find_products_by_size",
        "suggest_size",
        "lookup_size_chart",
        "check_stock",
        "send_product_photos",
        "product_details",
    }),
    retail.STAGE_PRODUCT: frozenset({
        "resolve_products",
        "product_details",
        "check_stock",
        "send_product_photos",
        "lookup_size_chart",
        "suggest_size",
    }),
    retail.STAGE_STOCK: frozenset({
        "check_stock",
        "product_details",
        "send_product_photos",
        "save_draft",
    }),
    retail.STAGE_CONTACTS: frozenset({
        "save_draft",
        "np_cities",
        "np_warehouses",
        "check_stock",
        "lookup_order",
    }),
    retail.STAGE_CONFIRM: frozenset({
        "save_draft",
        "create_payment",
        "check_stock",
        "lookup_order",
    }),
    retail.STAGE_PAY: frozenset({
        "create_payment",
        "lookup_order",
        "save_draft",
    }),
    retail.STAGE_DONE: frozenset({
        "lookup_order",
        "create_ttn",
        "handoff_human",
    }),
}


def select_tools(stage: str, all_tools: list[dict]) -> list[dict]:
    extra = _STAGE_EXTRA.get(stage) or _STAGE_EXTRA[retail.STAGE_DISCOVER]
    allowed = _CORE | extra
    out = [t for t in all_tools if (t.get("function") or {}).get("name") in allowed]
    # Fallback: не залишати модель без tools
    return out if out else all_tools