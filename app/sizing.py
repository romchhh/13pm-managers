"""Підбір розміру як у менеджерів 13pm: зріст + вага, без вигаданої сітки в см.

Правила зібрані з реальних рекомендацій у Facebook/Instagram:
165/58→S, 175/65→S, 168/70→S, 173/72→M, 176/80→L, 173/85→L,
186/100→3XL, 175/107→2XL, 186/110→4XL, 188/115→4XL;
>120 кг або UA 62+ — поза наявним рядом (макс 4XL / ~60).
"""
from __future__ import annotations

import re
from typing import Any

_SIZES = ("S", "M", "L", "XL", "2XL", "3XL", "4XL")
_SIZE_INDEX = {s: i for i, s in enumerate(_SIZES)}

_UA = {
    44: "S",
    46: "S",
    48: "M",
    50: "L",
    52: "XL",
    54: "2XL",
    56: "2XL",  # менеджери 13pm: 56 ≈ XXL/2XL (не 3XL)
    58: "4XL",
    60: "4XL",
}

# UA-розмір лише з явним маркером, щоб «165/58» або «вага 65» не ставали розміром 58/65.
_UA_SIZE = re.compile(
    r"(?:розмір|размер|р\.?\s*р\.?|роз)\s*[:=]?\s*(4[4-9]|5[0-9]|6[0-6])"
    r"|(?<!\d)(4[4-9]|5[0-9]|6[0-6])\s*(?:мій\s+)?(?:розмір|размер|р\.?\s*р\.?|роз)\b"
    r"|(?<!\d)(4[4-9]|5[0-9]|6[0-6])\s*р(?:оз|азмер)?\.?(?:\b|$)",
    re.I,
)


def _to_cm(raw: str | float | int | None) -> int | None:
    if raw is None:
        return None
    try:
        value = float(str(raw).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None
    if value < 3:
        value *= 100
    height = int(round(value))
    if 140 <= height <= 220:
        return height
    return None


def _to_kg(raw: str | float | int | None) -> int | None:
    if raw is None:
        return None
    try:
        weight = int(round(float(str(raw).replace(",", ".").strip())))
    except (TypeError, ValueError):
        return None
    if 40 <= weight <= 220:
        return weight
    return None


def _clean(text: str) -> str:
    text = text or ""
    # «164,.,78» / «164,78» / «164..78» → пара зріст/вага до того, як кома стане десятковою
    text = re.sub(
        r"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*[,.\s/;|–\-]+\s*(\d{2,3})(?!\d)",
        r"\1 \2",
        text,
    )
    # «1,76» / «1, 76» → метри; «185 80» уже пара вище
    text = re.sub(r"\b(1)\s*,\s*(\d{1,2})\b(?!\s*\d)", r"\1.\2", text, flags=re.I)
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)  # 80,5 кг
    # «1.70/88» / «1.67.  106кг» / «1м82см» — живі описки зі чатів
    text = re.sub(r"(?<!\d)(1\.\d{1,2})\s*[/,]\s*(\d{2,3})(?!\d)", r"\1 \2", text)
    text = re.sub(r"(?<!\d)(1\.\d{1,2})\.(?=\s|$|[^\d])", r"\1", text)
    text = re.sub(r"(?<!\d)1\s*[мm]\s*(\d{2})\s*(?:см|cm)?", r"1\1", text, flags=re.I)
    text = text.lower()
    # «175вес90» / «вес150» / «рост180» — склеєні RU/UA маркери
    text = re.sub(r"(?<=\d)вес(?=\d|\s|,|:|$)", " вага ", text)
    text = re.sub(r"(?<=\d)вага(?=\d)", " вага ", text)
    text = re.sub(r"\bвес(?=\d|\s|,|:)", "вага", text)
    text = re.sub(r"(?<![а-яіїєґ])рост(?=\d|\s|,|:)", "зріст", text)
    text = re.sub(r"(?<=\d)зріст(?=\d|\s|,|:|$)", " зріст ", text)
    return text


def next_size_up(size: str | None) -> str | None:
    """Наступна літера в ряду S…4XL (для «L малий → більший»)."""
    ns = (size or "").strip().upper().replace("Х", "X").replace("Л", "L")
    if ns == "XXL":
        ns = "2XL"
    if ns not in _SIZE_INDEX:
        return None
    i = _SIZE_INDEX[ns]
    if i + 1 >= len(_SIZES):
        return None
    return _SIZES[i + 1]


def next_size_down(size: str | None) -> str | None:
    ns = (size or "").strip().upper().replace("Х", "X").replace("Л", "L")
    if ns == "XXL":
        ns = "2XL"
    if ns not in _SIZE_INDEX:
        return None
    i = _SIZE_INDEX[ns]
    if i <= 0:
        return None
    return _SIZES[i - 1]


def parse_measurements(*texts: str) -> dict[str, Any]:
    """Збирає зріст/вагу/UA-розмір з одного або кількох повідомлень клієнта."""
    blob = "\n".join(t for t in texts if t).strip()
    height = weight = ua = None
    if not blob:
        return {"height_cm": None, "weight_kg": None, "ua_size": None, "complete": False}

    folded = _clean(blob)

    # Важливо: \d{2,3} перед \d.\d, інакше з «186» зчитується лише «1».
    # Після зріст/вага дозволений дефіс: «зріст-180», «вага-140».
    _sep = r"[:=\-–]?"
    _h = r"(?:\d{2,3}|1\.\d{1,2})"
    patterns = [
        # зріст … вага …
        (rf"(?:зріст|р[іо]ст|розт|висота)\s*{_sep}\s*({_h})\s*(?:м|см)?.{{0,40}}?(?:ваг[а-яіїєґa-z]*)\s*{_sep}\s*(\d{{2,3}})\s*(?:кг)?", False),
        # вага … зріст/розт …
        (rf"(?:ваг[а-яіїєґa-z]*)\s*{_sep}\s*(\d{{2,3}})\s*(?:кг)?.{{0,40}}?(?:зріст|р[іо]ст|розт|висота)\s*{_sep}\s*({_h})\s*(?:м|см)?", True),
        # 186 ріст вага 110
        (rf"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*(?:зріст|р[іо]ст|розт)\s*(?:ваг[а-яіїєґa-z]*)\s*{_sep}\s*(\d{{2,3}})", False),
        # 173 зріст … 72 вага (число може стояти перед або після слова)
        (r"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*(?:зріст|р[іо]ст|розт).{0,40}?(?<!\d)(\d{2,3})\s*(?:ваг[а-яіїєґa-z]*|кг)", False),
        (rf"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*(?:зріст|р[іо]ст|розт).{{0,40}}?(?:ваг[а-яіїєґa-z]*)\s*{_sep}\s*(\d{{2,3}})", False),
        (r"(?<!\d)(\d{2,3})\s*(?:ваг[а-яіїєґa-z]*|кг).{0,40}?(?<!\d)(1[5-9]\d|2[0-1]\d)\s*(?:зріст|р[іо]ст|розт)", True),
        (rf"(?:ваг[а-яіїєґa-z]*)\s*{_sep}\s*(\d{{2,3}}).{{0,40}}?(?<!\d)(1[5-9]\d|2[0-1]\d)\s*(?:зріст|р[іо]ст|розт)", True),
        # 1.75м … 107кг
        (r"(1\.\d{1,2})\s*м\.?\s*(?<!\d)(\d{2,3})\s*кг", False),
        # зріст 1.76 … 80 кг (без слова вага); (?<!\d) щоб «140кг» не стало «40»
        (rf"(?:зріст|р[іо]ст|розт|висота)\s*{_sep}\s*({_h})\s*(?:м|см)?.{{0,24}}?(?<!\d)(\d{{2,3}})\s*кг", False),
        # «180см 140кг» / «180см.;вага-140 кг» — нежадібний проміжок + (?<!\d)
        (r"(?<!\d)(\d{2,3})\s*см\.?.{0,24}?(?<!\d)(\d{2,3})\s*кг", False),
        (r"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*[-–/]\s*(\d{2,3})(?!\d)", False),
        (r"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*/\s*(\d{2,3})(?!\d)", False),
        # «175 вага 90» / «175 вес 90» (після _clean вес→вага) — без слова зріст
        (rf"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*(?:ваг[а-яіїєґa-z]*)\s*{_sep}\s*(\d{{2,3}})(?!\d)", False),
        (r"(?<!\d)(\d{2,3})\s*(?:ваг[а-яіїєґa-z]*|кг)\s+[^\d]{0,8}(?<!\d)(1[5-9]\d|2[0-1]\d)\b", True),
        # Найчастіше в чаті: «185 80», «185, 80», «1.85 80»
        (r"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*[,\s]+\s*(\d{2,3})(?!\d)", False),
        (r"(?<!\d)(1\.\d{1,2})\s*[/,]?\s+(\d{2,3})(?!\d)", False),
        (r"(?<!\d)(1\.\d{1,2})\s*/\s*(\d{2,3})(?!\d)", False),
        # «80кг 185» / «80 185см»
        (r"(?<!\d)(\d{2,3})\s*кг\s+[^\d]{0,12}(?<!\d)(1[5-9]\d|2[0-1]\d)\b", True),
        (r"(?<!\d)(\d{2,3})\s+[,\s]*(1[5-9]\d|2[0-1]\d)\s*(?:см|зріст|р[іо]ст)?\b", True),
    ]
    for pattern, swap in patterns:
        match = re.search(pattern, folded, re.I | re.S)
        if not match:
            continue
        a, b = match.group(1), match.group(2)
        if swap:
            weight = _to_kg(a)
            height = _to_cm(b)
        else:
            height = _to_cm(a)
            weight = _to_kg(b)
        if height and weight:
            break
        height = weight = None

    # Захист: «180см … 140кг» інколи зʼїдало «1» → вага 40 при зрості 180
    if height and weight and height >= 165 and weight <= 55:
        for m in re.finditer(r"(?<!\d)(1[0-9]{2}|2[0-1]\d)(?!\d)", folded):
            cand = int(m.group(1))
            if cand == height:
                continue
            if 56 <= cand <= 220:
                weight = cand
                break

    if height is None:
        for pat in (
            rf"(?:зріст|р[іо]ст|розт|висота)\s*{_sep}\s*({_h})",
            r"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*(?:зріст|р[іо]ст|розт|см)\b",
            r"(?<!\d)(1[5-9]\d|2[0-1]\d)\s*р\.?(?:\s|$|,)",
            r"(?<!\d)(1\.\d{1,2})(?:\s|$|[^\d])",
        ):
            m = re.search(pat, folded, re.I)
            if m:
                height = _to_cm(m.group(1))
                if height:
                    break
    if weight is None:
        for pat in (
            rf"(?:ваг[а-яіїєґa-z]*)\s*{_sep}\s*(\d{{2,3}})",
            r"(?<!\d)(\d{2,3})\s*(?:кг|ваг[а-яіїєґa-z]*)",
        ):
            m = re.search(pat, folded, re.I)
            if m:
                weight = _to_kg(m.group(1))
                if weight:
                    break

    m = _UA_SIZE.search(blob)
    if m:
        raw = next((g for g in m.groups() if g), None)
        try:
            ua = int(raw) if raw else None
        except (TypeError, ValueError):
            ua = None
    # Коротке «52» / «54.» у чаті про розмір — без маркера теж UA
    if ua is None and not (height and weight):
        alone = re.fullmatch(r"\s*(4[4-9]|5[0-9]|6[0-6])\s*[!?.]*", (blob or "").strip())
        if alone:
            try:
                ua = int(alone.group(1))
            except (TypeError, ValueError):
                ua = None

    # EU / великий номер («72 розмір», «розмір 70») — поза рядом UA 44–66
    oversized_ua = None
    if ua is None:
        big = re.search(
            r"(?:розмір|р\.?\s*р\.?|роз)\s*[:=]?\s*(6[8-9]|7\d|8\d|9\d)"
            r"|(?<!\d)(6[8-9]|7\d|8\d|9\d)\s*(?:мій\s+)?(?:розмір|р\.?\s*р\.?|роз)\b",
            blob or "",
            re.I,
        )
        if big:
            try:
                oversized_ua = int(next(g for g in big.groups() if g))
            except (TypeError, ValueError, StopIteration):
                oversized_ua = None

    waist = None
    wm = re.search(
        r"(?:пояс|талі[яюі]|обхват\s+(?:пояс\w*|талі[їіяю]?))\s*[:=]?\s*(\d{2,3})"
        r"|(\d{2,3})\s*(?:см\s*)?(?:в\s+)?(?:пояс[іу]?|талі[іїяю])",
        folded,
        re.I,
    )
    if wm:
        try:
            raw_w = int(next(g for g in wm.groups() if g))
        except (TypeError, ValueError, StopIteration):
            raw_w = 0
        # Повний обхват. 4XL у сітці ~100–110 см; 120+ вже поза рядом.
        if 60 <= raw_w <= 220:
            waist = raw_w

    return {
        "height_cm": height,
        "weight_kg": weight,
        "ua_size": ua,
        "waist_cm": waist,
        "oversized_ua": oversized_ua,
        "complete": bool(height and weight) or bool(ua),
    }


def _bump(size: str, steps: int = 1) -> str | None:
    idx = _SIZE_INDEX.get(size)
    if idx is None:
        return None
    nxt = idx + steps
    if nxt >= len(_SIZES):
        return None
    return _SIZES[nxt]


def _base_from_weight(weight: int) -> str | None:
    if weight <= 70:
        return "S"
    if weight <= 78:
        return "M"
    if weight <= 87:
        return "L"
    if weight <= 96:
        return "XL"
    if weight <= 107:
        return "2XL"
    if weight <= 113:
        return "3XL"
    if weight <= 120:
        return "4XL"
    return None


def recommend(height_cm: int | None = None, weight_kg: int | None = None, ua_size: int | None = None) -> dict[str, Any]:
    """Орієнтовний розмір 13pm за практикою менеджерів."""
    if ua_size and not (height_cm and weight_kg):
        if ua_size >= 62:
            return {
                "ok": True,
                "size": None,
                "alt": None,
                "confidence": "high",
                "reason": f"UA {ua_size} більше за наш максимальний ряд (до 60 / 4XL)",
                "out_of_range": True,
                "say": (
                    "Зараз максимум 4XL (близько 60) — для вас, швидше за все, буде малий. "
                    "Як зʼявляться більші — одразу напишемо."
                ),
                "needs_manager": True,
            }
        size = _UA.get(ua_size)
        if not size:
            return {"ok": False, "error": "Невідомий український розмір"}
        return {
            "ok": True,
            "size": size,
            "alt": None,
            "confidence": "medium",
            "reason": f"UA {ua_size} → {size}",
            "out_of_range": False,
            "say": f"По розміру {ua_size} ближче {size} 👌",
        }

    if not height_cm or not weight_kg:
        missing = []
        if not height_cm:
            missing.append("зріст")
        if not weight_kg:
            missing.append("вагу")
        return {
            "ok": False,
            "need": missing,
            "error": "Потрібні зріст і вага",
            "say": "Киньте зріст і вагу — підберу розмір 👌",
        }

    if weight_kg > 120:
        return {
            "ok": True,
            "size": None,
            "alt": None,
            "confidence": "high",
            "reason": f"{height_cm} см / {weight_kg} кг — потрібен 5–6XL, у наявності макс 4XL",
            "out_of_range": True,
            "say": (
                "Зараз максимум 4XL — для ваших параметрів може бути малий. "
                "Напишемо, коли зʼявляться більші 👌"
            ),
            "needs_manager": True,
        }

    size = _base_from_weight(weight_kg)
    reason = f"вага {weight_kg} кг → {size}"
    # Високі клієнти на великих розмірах — менеджер часто піднімає на один крок.
    if height_cm >= 185 and size in ("XL", "2XL", "3XL") and weight_kg >= 98:
        bumped = _bump(size)
        if bumped:
            reason += f"; зріст {height_cm} см → {bumped}"
            size = bumped

    if size is None:
        return {
            "ok": True,
            "size": None,
            "alt": None,
            "confidence": "high",
            "reason": reason,
            "out_of_range": True,
            "say": (
                "Під ваші параметри зараз немає розміру — максимум 4XL. "
                "Напишемо, як зʼявиться більший."
            ),
        }

    alt = None
    if weight_kg in (70, 78, 87, 96, 107, 113) and size != "4XL":
        alt = _bump(size)

    from . import style

    return {
        "ok": True,
        "size": size,
        "alt": alt,
        "confidence": "high",
        "reason": reason,
        "out_of_range": False,
        "height_cm": height_cm,
        "weight_kg": weight_kg,
        "say": style.size_ok(size, with_product=False),
    }


def _out_of_range(reason: str, say: str) -> dict[str, Any]:
    return {
        "ok": True,
        "size": None,
        "alt": None,
        "confidence": "high",
        "reason": reason,
        "out_of_range": True,
        "needs_manager": True,
        "say": say,
    }


def suggest_from_text(*texts: str) -> dict[str, Any]:
    from . import inventory

    parsed = parse_measurements(*texts)
    waist = parsed.get("waist_cm")
    too_wide = bool(waist and waist >= 120)
    blob = "\n".join(t for t in texts if t).strip()
    # «Розмір 56 (xxl)» / «2xxl (56розмір)» — явна літера важливіша за UA→таблицю
    letter_pref = inventory.extract_size_preference(blob) if blob else None
    if not letter_pref and blob:
        letter_pref = inventory.extract_size(blob)
    if letter_pref and letter_pref in _SIZES and (
        parsed.get("ua_size")
        or re.search(r"[2-7]\s*[xх]{1,4}\s*[lл]|[xх]{2,4}\s*[lл]", blob, re.I)
    ):
        result = {
            "ok": True,
            "size": letter_pref,
            "alt": None,
            "confidence": "high",
            "reason": f"клієнт вказав {letter_pref}",
            "out_of_range": False,
            "say": f"Беремо {letter_pref} 👌",
            "parsed": parsed,
            "size_source": "customer",
        }
        return result
    if parsed.get("oversized_ua"):
        result = _out_of_range(
            f"UA/EU {parsed['oversized_ua']} — поза рядом (макс ~60 / 4XL)",
            "Зараз в наявності максимум 4XL. Для такого розміру він може бути малий. "
            "Напишемо вам, коли зʼявляться більші розміри.",
        )
        result["parsed"] = parsed
        return result
    if not parsed["complete"] and not too_wide:
        return {
            "ok": False,
            "parsed": parsed,
            "say": "Напишіть, будь ласка, зріст і вагу — підберу розмір 👌",
        }
    if not parsed["complete"] and too_wide:
        result = _out_of_range(
            f"пояс {waist} см — більше за максимальний 4XL",
            "Пояс 120 см і більше — це вже понад наш максимум 4XL. "
            "Напишемо вам, коли зʼявляться більші розміри.",
        )
        result["parsed"] = parsed
        return result
    result = recommend(parsed["height_cm"], parsed["weight_kg"], parsed["ua_size"])
    result["parsed"] = parsed
    if too_wide and result.get("size"):
        result = _out_of_range(
            f"пояс {waist} см — більше за максимальний 4XL",
            "За обхватом пояса зараз максимум 4XL буде малий. "
            "Напишемо вам, коли зʼявляться більші розміри.",
        )
        result["parsed"] = parsed
    return result


def normalize_letter(raw: str | None) -> str | None:
    """Делегує в inventory.normalize_size — один мозок для описок (2xxl→2XL)."""
    from . import inventory

    ns = inventory.normalize_size(raw)
    if not ns:
        return None
    return ns if ns in _SIZES or ns in ("XS", "5XL", "6XL", "7XL") else None


def oversized_size_question(text: str) -> dict[str, Any] | None:
    """«Коли пошиєте 64–66 / 5XL?» — одразу OOR, не просити зріст знову."""
    t = (text or "").strip()
    if not t:
        return None
    ua_hit = re.search(
        r"(?<!\d)(6[2-6])\s*[-–/]\s*(6[2-6])(?!\d)"
        r"|(?<!\d)(6[2-6])\s*(?:мій\s+)?(?:розмір|р\.?\s*р\.?|роз)\b"
        r"|(?:розмір|р\.?\s*р\.?|роз)\s*[:=]?\s*(6[2-6])(?!\d)"
        r"|(?:велик\w*\s+розмір\w*.{0,24}|розмір\w*\s+як\w*.{0,12})(?<!\d)(6[2-6])(?!\d)",
        t,
        re.I,
    )
    if ua_hit:
        raw = next((g for g in ua_hit.groups() if g), "64")
        try:
            ua = int(raw)
        except (TypeError, ValueError):
            ua = 64
        return recommend(ua_size=max(ua, 62))
    if re.search(
        r"[5-7]\s*[xх]\s*[lл]|[5-7]\s*хл|"
        r"коли.{0,48}(?:поши|з.?явил|буд\w*\s+велик|велик\w*\s+розмір)|"
        r"поши\w*.{0,40}(?:велик|6[2-6]|[5-7]\s*[xххл])|"
        r"чи\s+буд\w*.{0,24}(?:5\s*[xх]|6[2-6]|більш)",
        t,
        re.I,
    ):
        return _out_of_range(
            "запит великих розмірів поза рядом (макс 4XL / ~60)",
            "Зараз максимум 4XL (близько 60) — більші поки не шиємо. "
            "Як зʼявляться, одразу напишемо 👌",
        )
    return None


def letter_out_of_range(size: str | None) -> bool:
    """5XL+ — поза наявним рядом (макс 4XL)."""
    if not size:
        return False
    from . import inventory

    s = inventory.normalize_size(size) or normalize_letter(size)
    if s in ("5XL", "6XL", "7XL"):
        return True
    return bool(re.match(r"[5-9]X?L$", (s or "").upper()))
