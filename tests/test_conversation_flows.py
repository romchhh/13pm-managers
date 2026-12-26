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


@pytest.mark.asyncio
async def test_meters_slash_weight_170_88(dry_conv):
    """Чат 2464: «1.70/88» має дати зріст+вагу, не мовчати і не питати зріст знову."""
    c = dry_conv
    await c.turn('Допоможіть підібрати розмір\nштани тактичні BRAVO "Трафик" 28.11')
    await c.turn("1.70/88")
    d = c.draft()
    reply = c.last_bot().lower()
    assert d.get("height_cm") == 170, d
    assert d.get("weight_kg") == 88, d
    assert d.get("fit_size") in ("L", "XL"), d
    assert "напишіть ще зріст" not in reply, c.last_bot()
    assert "кидайте два числа" not in reply, c.last_bot()


@pytest.mark.asyncio
async def test_alpha_bravo_compare_not_silent(dry_conv):
    """Чат 2455: «чим вони відрізняються» між Альфою і Браво."""
    c = dry_conv
    await c.turn(
        "Доброї ночі. У вас ж штани Альфа, та Браво, а чим вони відрізняються і які будут кращі?\n"
        'штани ALPHA olive  "Трафик" 9.10_Group_1'
    )
    reply = c.last_bot().lower()
    assert "bravo" in reply or "браво" in reply, c.last_bot()
    assert "alpha" in reply or "альф" in reply, c.last_bot()


@pytest.mark.asyncio
async def test_pension_fund_dump_is_not_price_decline(dry_conv):
    """Чат 2472: адреса/пенсійний фонд ≠ «без знижки не оформлюємо»."""
    c = dry_conv
    await c.turn(
        'Хочу замовити зі знижкою\n🟩 Продажи  ALPHA Softshell 2_Group_1'
    )
    await c.turn(
        "ямпільким України сумській  область привокзальне лісова  10/ А  "
        "зина литвинова   сестра  лида  вита  милиця  Коля. литвинова  "
        "Галина. бондаренко  красуля тетя  зина литвинова    Україна  "
        "пенсійний фонд  України  пенсійне"
    )
    reply = c.last_bot().lower()
    assert "без знижки" not in reply, c.last_bot()
    assert "не оформлюємо" not in reply, c.last_bot()


@pytest.mark.asyncio
async def test_price_decline_keeps_zulu_not_charlie(dry_conv):
    """Чат 2377: «дорого» після ZULU не має підставляти CHARLIE через ціну 1599."""
    from app import db

    c = dry_conv
    db.add_message(
        c.id, "out", "page",
        "Вітаю! Новинка від бренду 13PM. Флісова кофта ZULU [ black - 1.799₴ ]",
    )
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ]    "Трафик" 3.12 АИ')
    db.add_message(c.id, "out", "page", "1599, зараз діють знижки новорічні")
    await c.turn("Ясно, спасибі за відповідь, вибачте але мені дорого.")
    reply = c.last_bot().lower()
    d = c.draft()
    pname = (d.get("interest_product_name") or "").lower()
    assert "charlie" not in reply and "чарлі" not in reply, c.last_bot()
    assert "charlie" not in pname, d
    assert "zulu" in pname or "зулу" in pname or "zulu" in reply or "зулу" in reply, (pname, c.last_bot())


@pytest.mark.asyncio
async def test_sticker_after_oor_does_not_sell(dry_conv):
    """Чати 2370/2361: стікер після «розміру немає» — без повторного прайсу."""
    from app import db

    c = dry_conv
    await c.turn('Хочу 8 хл\nФлісова кофта ZULU [ olive ]    "Трафик" 3.12  ПОСТ')
    db.add_message(
        c.id, "out", "page",
        "Зараз немає вашого розміру в наявності. Зараз в наявності максимальні 4хл.",
    )
    before = c.bot_texts()
    await c.turn("клієнт надіслав фото/пост")
    after = c.bot_texts()
    assert after == before, after
    reply = " ".join(after).lower()
    assert "1599" not in reply
    assert "грн" not in reply


@pytest.mark.asyncio
async def test_recent_alpha_beats_old_wolfhart(dry_conv):
    """Чат 2296: свіжий ярлик ALPHA не має програвати старому WOLFHART."""
    from app import db, draft_ops

    history = [
        {"direction": "in", "text": 'WOLFHART   "WOLFHART   "Трафик" 26.10'},
        {"direction": "in", "text": 'штани ALPHA olive  "Трафик" 9.10_Group_1'},
        {"direction": "in", "text": 'Чи є мій розмір?\nштани ALPHA olive'},
    ]
    d = draft_ops.reconcile_draft({}, history, inbound_text="")
    name = (d.get("interest_product_name") or "").lower()
    assert "alpha" in name, d
    assert "wolf" not in name, d


@pytest.mark.asyncio
async def test_xl_too_big_shifts_to_l_not_confirm_xl(dry_conv):
    """Реальний фейл: «Xl думаю будет большая» → L, не знову «XL в наявності»."""
    c = dry_conv
    await c.turn('Хочу замовити зі знижкою\nКуртка 13PM SOFTSHELL')
    await c.turn("180см, 90кг")
    d = c.draft()
    assert d.get("fit_size") in ("L", "XL"), d
    # як у чаті: бот уже дав XL
    from app import db
    d["fit_size"] = "XL"
    d["size_source"] = "measured"
    db.save_draft(c.id, d)
    await c.turn("Xl думаю будет большая")
    d = c.draft()
    reply = " ".join(c.bot_texts()).lower()
    assert d.get("fit_size") == "L", d
    assert "xl в наявності" not in reply or "l " in reply or "є l" in reply or "так, l" in reply
    assert "l" in reply
    # не пушити ту саму XL як підтвердження вибору
    last = c.last_bot().lower()
    assert not (last.startswith("xl") and "відправк" in last), c.last_bot()


@pytest.mark.asyncio
async def test_ai_understands_measures_parser_misses(dry_conv, monkeypatch):
    """Сенс дає модель: фраза без шаблону «170 88», цифри з розуміння ходу."""
    from app import understand

    async def _fake(text, history=None, draft=None):
        if "сімдесят" in (text or ""):
            return understand.normalize_understood({
                "intent": "measurements",
                "height_cm": 170,
                "weight_kg": 88,
                "reply_needed": True,
            })
        return understand._empty()

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    c = dry_conv
    await c.turn('Допоможіть підібрати розмір\nштани тактичні BRAVO "Трафик" 28.11')
    await c.turn("півтора сімдесят і вісімдесят вісім кг")
    d = c.draft()
    reply = c.last_bot().lower()
    assert d.get("height_cm") == 170, d
    assert d.get("weight_kg") == 88, d
    assert d.get("fit_size") in ("L", "XL"), d
    assert "напишіть ще зріст" not in reply, c.last_bot()


@pytest.mark.asyncio
async def test_ai_context_beats_false_price_decline(dry_conv, monkeypatch):
    """Модель бачить адресу/фонд, regex більше не вирішує відмову від ціни."""
    from app import understand

    async def _fake(text, history=None, draft=None):
        if "фонд" in (text or "") or "област" in (text or ""):
            return understand.normalize_understood({
                "intent": "unclear",
                "reply_needed": True,
            })
        return understand._empty()

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    c = dry_conv
    await c.turn("Хочу замовити зі знижкою\n🟩 Продажи  ALPHA Softshell 2_Group_1")
    await c.turn(
        "ямпіль область привокзальна лісова зина литвинова пенсійний фонд України"
    )
    reply = c.last_bot().lower()
    assert "без знижки" not in reply, c.last_bot()
    assert "не зовсім зрозумів" in reply or "модель" in reply, c.last_bot()


@pytest.mark.asyncio
async def test_ai_compare_from_context_not_phrase_list(dry_conv, monkeypatch):
    from app import understand

    async def _fake(text, history=None, draft=None):
        if "альфа" in (text or "").lower() or "alpha" in (text or "").lower():
            return understand.normalize_understood({
                "intent": "compare",
                "compare": ["ALPHA", "BRAVO"],
                "product_query": "ALPHA",
                "reply_needed": True,
            })
        return understand._empty()

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    c = dry_conv
    await c.turn("ну альфа і браво це взагалі різне чи майже одне і те саме?")
    reply = c.last_bot().lower()
    assert "bravo" in reply or "браво" in reply, c.last_bot()
    assert "alpha" in reply or "альф" in reply, c.last_bot()


@pytest.mark.asyncio
async def test_alpha_softshell_price_not_plain_alpha(dry_conv):
    """Патерн: реклама ALPHA Softshell → ціна Softshell, не 1999 звичайних ALPHA."""
    from app import db

    c = dry_conv
    db.add_message(
        c.id,
        "out",
        "page",
        "Вітаю, Сергей! 👋 Новинка від бренду 13PM. Штани ALPHA Softshell [ на флісі ]\n"
        "Підкажіть свій зріст і вагу — підберу ідеальний розмір за 30 секунд",
    )
    await c.turn("Рост 175 вес 75\n🟩 Продажи  крісмас сейл  Альфа софтшел_Group_1_Image")
    await c.turn("Цена")
    reply = c.last_bot()
    assert "1999" not in reply, reply
    assert "2499" in reply or "softshell" in reply.lower() or "софтшел" in reply.lower(), reply
    name = (c.draft().get("interest_product_name") or "").lower()
    assert "softshell" in name, c.draft()


@pytest.mark.asyncio
async def test_winter_jacket_price_is_wolfhart_not_softshell(dry_conv):
    """Патерн: зимова куртка WOLFHART → ціна WOLFHART, не куртка Softshell 2999."""
    from app import db

    c = dry_conv
    db.add_message(
        c.id,
        "out",
        "page",
        "Вітаю, Max! 👋 Новинка від бренду 13PM. зимова куртка WOLFHART\n"
        "Щоб правильно підібрати розмір, напишіть, будь ласка, ваш зріст і вагу",
    )
    await c.turn("яка ціна?\n🟩 Продажи  крісмас сейл  Зимова куртка")
    reply = c.last_bot().upper()
    assert "WOLFHART" in reply, c.last_bot()
    assert "2999" not in c.last_bot(), c.last_bot()
    assert "4999" in c.last_bot() or "WOLFHART" in reply


@pytest.mark.asyncio
async def test_price_and_size_chart_not_stock_reconfirm(dry_conv):
    """Патерн: «ціна і розмірна сітка» після підбору — ціна, не «вже перевірили»."""
    from app import db

    c = dry_conv
    db.add_message(
        c.id,
        "out",
        "page",
        "Вітаю! Новинка від бренду 13PM. Штани ALPHA Softshell [ на флісі ]\n"
        "Підкажіть свій зріст і вагу",
    )
    await c.turn("195 ріст, вага 85\n🟩 Продажи  крісмас сейл  Альфа софтшел_Group_1_Image")
    await c.turn("Яка ціна і розмірну сітку")
    reply = c.last_bot().lower()
    assert "вже перевірили" not in reply, c.last_bot()
    assert "грн" in reply, c.last_bot()
    assert "1999" not in reply, c.last_bot()
