#!/usr/bin/env python3
"""CLI: перевірка LP-CRM ключів і getProducts."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import crm  # noqa: E402


async def main() -> None:
    probe = await crm.probe()
    print(json.dumps(probe, ensure_ascii=False, indent=2))
    products = await crm.fetch_products()
    print(json.dumps({
        "fetch_ok": products.get("ok"),
        "endpoint": products.get("endpoint"),
        "error": products.get("error"),
        "count": len(products.get("products") or []),
        "sample": (products.get("products") or [])[:2],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
