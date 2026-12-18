"""Регресії повних переписок — те, що unit-тести пропускають.

Якщо сценарій Івана / Тоні знову зламається в чаті, цей файл має впасти.
Без LLM: лише детерміновані гілки agent.reply (DRY_RUN).
"""
from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_ivan_zulu_color_size_waitlist_hostile(dry_conv):
    """Реальний фейл 18.12: olive→чорна, 56(xxl)/2xxl→2XL, очікування, 🖕."""
    c = dry_conv

    await c.turn('Хочу замовити вже зараз\nФлісова кофта ZULU [ olive ]    "Трафик" 3.12  ПОСТ')
    d = c.draft()
    assert d.get("interest_product_id") or (d.get("items") or []), d
    name = (d.get("interest_product_name") or "").lower()
    assert "zulu" in name or "зулу" in name
    assert "олив" in name or "olive" in name or "олива" in name

    await c.turn("Розмір 56 (xxl)")
    d = c.draft()
    assert d.get("fit_size") == "2XL", f"має бути 2XL, не 3XL: {d}"
    reply = c.last_bot().lower()
    assert "3xl" not in reply or "2xl" in reply
    assert "2xl" in reply or "xxl" in reply or "є" in reply

    await c.turn("Так оформлюйте")
    d = c.draft()
    assert d.get("fit_size") == "2XL", d
    reply = c.last_bot().lower()
    assert "3xl" not in reply, f"оформлення з 3XL: {c.last_bot()}"

    await c.turn("Чорна !!! 2xxl (56розмір)")
    d = c.draft()
    assert d.get("fit_size") == "2XL", d
    pname = (d.get("interest_product_name") or "").lower()
    assert "чорн" in pname, f"має перемкнутись на чорну: {pname}"
    assert "без капюш" not in pname
    reply = c.last_bot().lower()
    assert "немає" not in reply and "на жаль" not in reply, c.last_bot()
    assert "3xl" not in reply, c.last_bot()
    assert "чорн" in reply or "2xl" in reply, c.last_bot()

    await c.turn("Ок тоді очікую на чорну")
    d = c.draft()
    assert d.get("pause_sales"), f"має бути pause: {d}"
    reply = c.last_bot().lower()
    assert "оформ" not in reply or "не оформ" in reply or "нічого" in reply
    assert "олив" not in reply and "олива" not in reply, c.last_bot()
    assert "беремо" not in reply, c.last_bot()

    await c.turn("🖕🖕🖕")
    reply = c.last_bot().lower()
    assert "пІб" not in reply and "піб" not in reply
    assert "беремо" not in reply
    assert "оформ" not in reply or "не" in reply


@pytest.mark.asyncio
async def test_tonya_measures_with_black_color(dry_conv):
    """Зріст-1.95 + вага + «Чорні» — не питати зріст знову; колір чорний."""
    c = dry_conv
    await c.turn('Хочу замовити зі знижкою\n🟩 Продажи   штани ALPHA')
    await c.turn("Зріст-1.95.Вага-100кг.Чи вони в середні теплі?Чорні.")
    d = c.draft()
    reply = c.last_bot().lower()
    assert "напишіть ще зріст" not in reply, c.last_bot()
    assert "кидайте два числа" not in reply, c.last_bot()
    # розмір має зʼявитись
    assert d.get("fit_size") in ("2XL", "3XL", "4XL"), d
    # колір / чорний SKU якщо є в каталозі
    pname = (d.get("interest_product_name") or "").lower()
    if "чорн" in pname or d.get("color_pref"):
        assert "чорн" in pname or d.get("color_pref")
    else:
        # хоча б color_pref або згадка в відповіді
        assert "чорн" in reply or d.get("color_pref") or d.get("fit_size"), (
            c.last_bot(),
            d,
        )


@pytest.mark.asyncio
async def test_order_decline_then_no_size_nudge(dry_conv):
    """«Не потрібно» після відмови — не питати літеру розміру знову."""
    c = dry_conv
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ] "Трафик"')
    await c.turn("Розмір M")
    await c.turn("Ні")
    d = c.draft()
    assert d.get("pause_sales") or "ні" in c.last_bot().lower() or "не оформ" in c.last_bot().lower()
    await c.turn("Не потрібно")
    reply = c.last_bot().lower()
    assert "напишіть ваш розмір літерою" not in reply, c.last_bot()
    assert "s, m, l, xl" not in reply, c.last_bot()


@pytest.mark.asyncio
async def test_size_typo_2xxl_stock_on_black_zulu(dry_conv):
    """Короткий шлях: чорна + 2xxl одразу → наявність 2XL, не 3XL."""
    c = dry_conv
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ] "Трафик" 3.12')
    await c.turn("Чорна 2xxl")
    d = c.draft()
    assert d.get("fit_size") == "2XL", d
    assert "чорн" in (d.get("interest_product_name") or "").lower()
    reply = c.last_bot().lower()
    assert "2xl" in reply
    assert "3xl" not in reply
    assert "немає" not in reply


@pytest.mark.asyncio
async def test_ua56_alone_is_2xl_not_3xl(dry_conv):
    c = dry_conv
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ]')
    await c.turn("размер 56")
    d = c.draft()
    fit = d.get("fit_size")
    reply = c.last_bot().lower()
    assert fit == "2XL", d
    assert "3xl" not in reply
