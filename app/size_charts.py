"""Розмірні сітки 13pm (см). Зберігаються в knowledge (topic=size_chart) і тут як seed."""
from __future__ import annotations

import json
import re
from typing import Any

from . import db

# Seed з офіційних сіток бренду (значення в см, як на таблицях).
CHARTS: list[dict[str, Any]] = [
    {
        "id": "size-chart-olive-fleece",
        "model": "Olive fleece",
        "aliases": ["olive", "олів", "флісова кофта olive", "кофта olive"],
        "category": "худі",
        "title": "Розмірна сітка — флісова кофта Olive",
        "sizes": ["S", "M", "L", "XL", "2XL", "3XL", "4XL"],
        "rows": [
            {"key": "plechi", "label": "плечі [A]", "values": [57, 58, 61, 62, 65, 67, 70]},
            {"key": "rukav", "label": "довжина рукава [B]", "values": [67, 67, 67, 67, 67, 68, 68]},
            {"key": "grudy_half", "label": "напівобхват грудей [C]", "values": [51, 54, 55, 57, 59, 59, 63]},
            {"key": "spyna", "label": "довжина по спині [D]", "values": [67, 66, 67, 68, 71, 71, 71]},
        ],
        "notes": "Значення в см.",
    },
    {
        "id": "size-chart-zulu",
        "model": "Zulu",
        "aliases": ["zulu", "зулу", "флісова кофта zulu", "кофта zulu"],
        "category": "худі",
        "title": "Розмірна сітка — флісова кофта Zulu",
        "sizes": ["S", "M", "L", "XL", "2XL", "3XL", "4XL"],
        "rows": [
            {"key": "plechi", "label": "плечі [A]", "values": [52, 56, 57, 60, 64, 65, 71]},
            {"key": "rukav", "label": "довжина рукава [B]", "values": [69, 69, 70, 70, 71, 72, 74]},
            {"key": "grudy_half", "label": "напівобхват грудей [C]", "values": [40, 45, 47, 47, 53, 54, 59]},
            {"key": "spyna", "label": "довжина по спині [D]", "values": [68, 69, 70, 70, 70, 71, 73]},
        ],
        "notes": "Значення в см.",
    },
    {
        "id": "size-chart-wolfhart",
        "model": "WOLFHART",
        "aliases": ["wolfhart", "вольфхарт", "wolf", "зимова куртка wolfhart"],
        "category": "куртка",
        "title": "Розмірна сітка — зимова куртка WOLFHART",
        "sizes": ["S", "M", "L", "XL", "2XL", "3XL", "4XL"],
        "rows": [
            {"key": "grudy_half", "label": "напівобхват грудей [A]", "values": [59, 61, 64, 66, 68, 70, 72]},
            {"key": "rukav", "label": "довжина рукава [B]", "values": [70, 70, 70, 71, 71, 73, 74]},
            {"key": "nyz_half", "label": "довжина по низу [C]", "values": [55, 56, 57, 60, 61, 64, 66]},
            {"key": "spyna", "label": "довжина по спині [D]", "values": [70, 70, 71, 72, 74, 77, 78]},
        ],
        "notes": "Значення в см.",
    },
    {
        "id": "size-chart-alpha-softshell-pants",
        "model": "Alpha Softshell",
        "aliases": ["alpha softshell", "альфа softshell", "штани alpha", "alpha штани"],
        "category": "штани",
        "title": "Розмірна сітка — штани тактичні Alpha Softshell",
        "sizes": ["S", "M", "L", "XL", "2XL", "3XL", "4XL"],
        "rows": [
            {
                "key": "poyas_half",
                "label": "напівобхват поясу [A]",
                "values": [34, 38, 40, 42, 46, 46, 51],
            },
            {"key": "bedra_half", "label": "напівобхват бедр [B]", "values": [48, 49, 51, 53, 56, 58, 60]},
            {"key": "krok", "label": "довжина кроку [C]", "values": [79, 81, 84, 87, 88, 87, 86]},
            {"key": "bik", "label": "довжина по боковому шву [D]", "values": [103, 103, 107, 109, 109, 111, 112]},
        ],
        "notes": "Пояс: бокові еластичні вставки, розтягнення залежно від розміру до 14 см. Значення в см.",
    },
    {
        "id": "size-chart-pants-tactical",
        "model": "Штани тактичні",
        "aliases": ["штани тактичні", "тактичні штани", "bravo штани", "delta штани"],
        "category": "штани",
        "title": "Розмірна сітка — штани тактичні",
        "sizes": ["XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL"],
        "rows": [
            {
                "key": "poyas_half",
                "label": "напівобхват поясу [A]",
                "values": [35, 38, 40, 40, 41, 46, 46, 48],
            },
            {"key": "bedra_half", "label": "напівобхват бедр [B]", "values": [46, 47, 48, 51, 52, 53, 54, 57]},
            {"key": "krok", "label": "довжина кроку [C]", "values": [78, 79, 80, 84, 85, 86, 86, 87]},
            {"key": "bik", "label": "довжина по боковому шву [D]", "values": [102, 103, 105, 108, 109, 110, 112, 112]},
        ],
        "notes": "Пояс: бокові еластичні вставки, розтягнення залежно від розміру до 14 см. Значення в см.",
    },
    {
        "id": "size-chart-charlie",
        "model": "Charlie",
        "aliases": ["charlie", "чарлі", "кофта charlie", "фліс charlie"],
        "category": "худі",
        "title": "Розмірна сітка — кофта флісова Charlie",
        "sizes": ["S", "M", "L", "XL", "XXL"],
        "rows": [
            {"key": "plechi", "label": "плечі [A]", "values": [96, 104, 102, 102, 42]},
            {"key": "rukav", "label": "довжина рукава [B]", "values": [58, 60, 65, 63, 63]},
            {"key": "grudy", "label": "обхват грудей [C]", "values": [104, 108, 108, 110, 122]},
        ],
        "notes": (
            "Значення в см як на таблиці бренду. "
            "У Charlie для грудей вказано повний обхват; XXL у колонці плечей виглядає аномально — "
            "при сумніві звіряй з фото сітки або уточни по замірах клієнта."
        ),
    },
]


def chart_to_markdown(chart: dict[str, Any]) -> str:
    sizes = chart.get("sizes") or []
    rows = chart.get("rows") or []
    header = "| параметр | " + " | ".join(sizes) + " |"
    sep = "| --- | " + " | ".join(["---"] * len(sizes)) + " |"
    lines = [
        f"Модель: {chart.get('model') or ''}",
        f"Категорія: {chart.get('category') or ''}",
        "Одиниці: см",
        "",
        header,
        sep,
    ]
    for row in rows:
        vals = row.get("values") or []
        cells = [str(vals[i]) if i < len(vals) else "—" for i in range(len(sizes))]
        lines.append("| " + (row.get("label") or row.get("key") or "") + " | " + " | ".join(cells) + " |")
    notes = (chart.get("notes") or "").strip()
    if notes:
        lines.extend(["", "Примітки: " + notes])
    lines.extend([
        "",
        "Для клієнта: називай лише потрібний рядок/розмір, не сипи всю таблицю без запиту.",
        "Підбір літери за зростом/вагою лишається через suggest_size; сітка — для уточнення обхватів.",
        "",
        "<!--size_chart_json-->",
        json.dumps({
            "model": chart.get("model"),
            "aliases": chart.get("aliases") or [],
            "category": chart.get("category"),
            "sizes": sizes,
            "rows": rows,
            "notes": notes,
        }, ensure_ascii=False),
        "<!--/size_chart_json-->",
    ])
    return "\n".join(lines)


def chart_to_article(chart: dict[str, Any]) -> dict[str, Any]:
    aliases = chart.get("aliases") or []
    tags = ["розмірна сітка", "сітка", "см", chart.get("model") or "", chart.get("category") or ""]
    tags.extend(aliases)
    tags = [t for t in tags if t]
    return {
        "id": chart["id"],
        "topic": "size_chart",
        "title": chart.get("title") or f"Розмірна сітка — {chart.get('model')}",
        "tags": tags,
        "body": chart_to_markdown(chart),
    }


def parse_chart_json(body: str) -> dict[str, Any] | None:
    m = re.search(r"<!--size_chart_json-->\s*(\{.*?\})\s*<!--/size_chart_json-->", body or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def ensure_seed() -> int:
    """Підсіює сітки в knowledge (не затирає manual)."""
    from . import knowledge
    knowledge.ensure()
    articles = [chart_to_article(c) for c in CHARTS]
    return db.upsert_knowledge(articles, origin="static")


def list_charts() -> list[dict[str, Any]]:
    ensure_seed()
    out = []
    for a in db.list_knowledge():
        if (a.get("topic") or "") != "size_chart":
            continue
        data = parse_chart_json(a.get("body") or "") or {}
        out.append({
            "id": a["id"],
            "title": a.get("title"),
            "origin": a.get("origin"),
            "updated_at": a.get("updated_at"),
            "model": data.get("model") or a.get("title"),
            "category": data.get("category"),
            "sizes": data.get("sizes") or [],
            "rows": data.get("rows") or [],
            "aliases": data.get("aliases") or [],
            "notes": data.get("notes") or "",
            "body": a.get("body") or "",
        })
    return out


def find_chart(query: str) -> dict[str, Any] | None:
    """Знайти сітку за назвою моделі / тексту клієнта."""
    q = (query or "").lower().strip()
    if not q:
        return None
    charts = list_charts()
    # точніші матчі спочатку
    scored: list[tuple[int, dict]] = []
    for c in charts:
        blob = " ".join([
            c.get("id") or "",
            c.get("title") or "",
            c.get("model") or "",
            " ".join(c.get("aliases") or []),
        ]).lower()
        score = 0
        model = (c.get("model") or "").lower()
        if model and model in q:
            score += 20
        for al in c.get("aliases") or []:
            al = (al or "").lower()
            if len(al) >= 3 and al in q:
                score += 12
        if "wolf" in q and "wolf" in blob:
            score += 10
        if "zulu" in q or "зулу" in q:
            if "zulu" in blob or "зулу" in blob:
                score += 10
        if "charlie" in q or "чарлі" in q:
            if "charlie" in blob:
                score += 10
        if "olive" in q or "олів" in q:
            if "olive" in blob:
                score += 10
        if "alpha" in q and "softshell" in q and "alpha" in blob and "pants" in (c.get("id") or ""):
            score += 14
        if re.search(r"штан", q) and (c.get("category") or "") == "штани":
            score += 3
        if re.search(r"куртк", q) and (c.get("category") or "") == "куртка":
            score += 3
        if score:
            scored.append((score, c))
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], x[1].get("id") or ""))
    return scored[0][1]


def format_chart_for_client(chart: dict[str, Any], size: str | None = None) -> str:
    """Короткий текст сітки для відповіді (вся або один розмір)."""
    sizes = chart.get("sizes") or []
    rows = chart.get("rows") or []
    title = chart.get("title") or chart.get("model") or "Розмірна сітка"
    if size:
        ns = size.upper().replace("ХХЛ", "XXL").replace("ХЛ", "XL")
        if ns == "XXL" and "XXL" not in sizes and "2XL" in sizes:
            ns = "2XL"
        if ns not in sizes:
            size = None
        else:
            idx = sizes.index(ns)
            lines = [f"{title} — розмір {ns} (см):"]
            for row in rows:
                vals = row.get("values") or []
                if idx < len(vals):
                    lines.append(f"• {row.get('label')}: {vals[idx]}")
            notes = (chart.get("notes") or "").strip()
            if notes:
                lines.append(notes.split(".")[0] + ".")
            return "\n".join(lines)
    # повна таблиця компактно
    lines = [f"{title} (см):", "Розміри: " + ", ".join(sizes)]
    for row in rows:
        vals = row.get("values") or []
        pairs = [f"{sizes[i]}={vals[i]}" for i in range(min(len(sizes), len(vals)))]
        lines.append(f"{row.get('label')}: " + ", ".join(pairs))
    notes = (chart.get("notes") or "").strip()
    if notes:
        lines.append(notes)
    return "\n".join(lines)


def build_from_form(payload: dict[str, Any]) -> dict[str, Any]:
    """Зібрати chart dict з форми адмінки."""
    model = (payload.get("model") or "").strip()
    if not model:
        raise ValueError("Вкажіть модель")
    sizes_raw = payload.get("sizes") or "S,M,L,XL,2XL,3XL,4XL"
    if isinstance(sizes_raw, str):
        sizes = [s.strip().upper() for s in sizes_raw.replace(";", ",").split(",") if s.strip()]
    else:
        sizes = [str(s).strip().upper() for s in sizes_raw if str(s).strip()]
    if not sizes:
        raise ValueError("Вкажіть розміри")
    rows_in = payload.get("rows") or []
    rows = []
    for r in rows_in:
        if not isinstance(r, dict):
            continue
        label = (r.get("label") or "").strip()
        if not label:
            continue
        vals = r.get("values") or []
        if isinstance(vals, str):
            vals = [v.strip() for v in vals.replace(";", ",").split(",")]
        nums = []
        for v in vals:
            try:
                nums.append(int(round(float(str(v).replace(",", ".")))))
            except (TypeError, ValueError):
                nums.append(0)
        while len(nums) < len(sizes):
            nums.append(0)
        rows.append({
            "key": re.sub(r"[^a-z0-9]+", "_", label.lower())[:40] or "param",
            "label": label,
            "values": nums[: len(sizes)],
        })
    if not rows:
        raise ValueError("Додайте хоча б один параметр")
    aliases = payload.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [a.strip() for a in aliases.split(",") if a.strip()]
    from . import knowledge
    aid = (payload.get("id") or "").strip() or knowledge.slugify_id(f"size-chart-{model}")
    if not aid.startswith("size-chart-"):
        aid = "size-chart-" + aid
    return {
        "id": aid[:64],
        "model": model,
        "aliases": aliases or [model.lower()],
        "category": (payload.get("category") or "general").strip() or "general",
        "title": (payload.get("title") or f"Розмірна сітка — {model}").strip(),
        "sizes": sizes,
        "rows": rows,
        "notes": (payload.get("notes") or "Значення в см.").strip(),
    }
