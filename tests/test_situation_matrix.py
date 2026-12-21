"""Матриця ситуацій: класи сценаріїв, не лише регресії з живих чатів.

Мета — щоб resolve_situation + відповідь не плутали waitlist/later/thanks/decline
і не вимагали новий regex на кожну фразу.
"""
from __future__ import annotations

import pytest

from app import humanize, retail
from app.humanize import resolve_situation


def _u(intent: str, **extra) -> dict:
    from app.understand import normalize_understood

    return normalize_understood({"intent": intent, **extra})


MGR_OOR = (
    "Вітаємо, зараз відшиваємо максимум 4-5ХЛ\n"
    "Індивідуально відшиваємо тільки під ОПТ"
)
HIST_OOR = [{"direction": "out", "sender": "page", "text": MGR_OOR}]


@pytest.mark.parametrize(
    "text,understood,history,draft,want",
    [
        # --- waitlist vs later/thanks ---
        (
            "Дякую за інформацію. Якщо щось зміниться, повідомте мене будь ласка",
            _u("later"),
            HIST_OOR,
            {},
            "waitlist",
        ),
        (
            "Дякую за інформацію. Якщо щось зміниться, повідомте мене будь ласка",
            _u("thanks"),
            HIST_OOR,
            {},
            "waitlist",
        ),
        (
            "напишіть як зʼявиться більший",
            _u("thanks"),
            [{"direction": "out", "text": "Зараз максимум 4XL"}],
            {},
            "waitlist",
        ),
        (
            "якщо зʼявиться 5хл — дайте знать",
            _u("later"),
            [],
            {},
            "waitlist",
        ),
        (
            "Ок тоді очікую на чорну",
            _u("order"),
            [],
            {},
            "waitlist",
        ),
        (
            "буду чекати на оновлення",
            _u("thanks"),
            [],
            {},
            "waitlist",
        ),
        # коротке «напишіть мені» лише після закритої теми
        (
            "напишіть мені будь ласка",
            _u("thanks"),
            HIST_OOR,
            {},
            "waitlist",
        ),
        # --- тиша після OOR (не «коли будете готові») ---
        (
            "Дякую",
            _u("later"),
            HIST_OOR,
            {},
            "soft_ack",
        ),
        (
            "Ок 👍",
            _u("later"),
            HIST_OOR,
            {},
            "soft_ack",
        ),
        (
            "+",
            None,
            [],
            {"out_of_range_notified": True},
            "soft_ack",
        ),
        (
            "Добре",
            _u("later"),
            [{"direction": "out", "text": "Добре 👌 Як зʼявиться — одразу напишемо"}],
            {"pause_sales": True},
            "soft_ack",
        ),
        (
            "дякую, напишу пізніше",
            _u("later"),
            HIST_OOR,
            {},
            "soft_ack",
        ),
        # --- справжній later ---
        (
            "Добре, потім замовлю після зарплати",
            None,
            [],
            {},
            "later",
        ),
        (
            "подумаю",
            _u("thanks"),
            [],
            {},
            "later",
        ),
        (
            "подумаю і напишу",
            _u("thanks"),
            [],
            {},
            "later",
        ),
        (
            "Пізніше замовлю, після зарплати",
            _u("later"),
            [],
            {},
            "later",
        ),
        # later після OOR → тихий soft (не reopen sales)
        (
            "потім замовлю після зарплати",
            _u("later"),
            HIST_OOR,
            {},
            "soft_ack",
        ),
        # --- decline vs товарний запит ---
        (
            "пенсійний фонд і яка ціна штанів",
            _u("price"),
            [],
            {},
            None,
        ),
        (
            "не цікаво, яка ціна у BRAVO?",
            _u("price"),
            [],
            {},
            None,
        ),
        (
            "вибачте але мені дорого",
            _u("decline_price"),
            [],
            {},
            "price_decline",
        ),
        (
            "без знижки не беру",
            None,
            [],
            {},
            "price_decline",
        ),
        # --- hostile / order decline ---
        (
            "🖕",
            _u("thanks"),
            [],
            {},
            "hostile",
        ),
        (
            "Ні",
            None,
            [],
            {},
            "order_decline",
        ),
        # --- size feedback ---
        (
            "Xl думаю будет большая",
            _u("size_down", size="XL"),
            [],
            {},
            None,
        ),
        (
            "L будет мала",
            _u("size_up", size="L"),
            [],
            {},
            None,
        ),
        # AI waitlist без явних слів у правилі
        (
            "ок",
            _u("waitlist"),
            HIST_OOR,
            {},
            "waitlist",
        ),
    ],
)
def test_resolve_situation_matrix(text, understood, history, draft, want):
    got = resolve_situation(
        text, understood=understood, history=history, draft=draft or {},
    )
    assert got == want, (text, got, want)


def test_size_fit_feedback_classes():
    assert retail.size_fit_feedback("XL буде великий", current_size="XL")["to_size"] == "L"
    assert retail.size_fit_feedback("L малий", current_size="L")["to_size"] == "XL"
    assert retail.size_fit_feedback("2XL завеликий", current_size="2XL")["to_size"] == "XL"
    assert retail.size_fit_feedback("беру XL", current_size="L") is None


def test_closed_size_topic_detects_sewing_limit():
    assert humanize.history_closed_size_topic(HIST_OOR) is True
    assert humanize.history_closed_size_topic(
        [{"direction": "out", "text": "Є XL 👌 Бажаєте замовити?"}]
    ) is False


@pytest.mark.asyncio
async def test_notify_after_oor_is_waitlist_not_later_ack(dry_conv, monkeypatch):
    """Клас: після ліміту розміру клієнт просить повідомити → waitlist, не ack_soft."""
    from app import db, understand

    async def _fake(text, history=None, draft=None):
        return understand.normalize_understood({"intent": "later", "reply_needed": True})

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    c = dry_conv
    db.add_message(c.id, "out", "page", MGR_OOR)
    await c.turn(
        "Дякую за інформацію. Якщо щось зміниться, повідомте мене будь ласка 🙏🏼"
    )
    reply = c.last_bot().lower()
    assert "коли будете готові" not in reply, c.last_bot()
    assert "напишемо" in reply or "зʼявиться" in reply or "з'явиться" in reply, c.last_bot()
    assert c.draft().get("pause_sales")


@pytest.mark.asyncio
async def test_thanks_only_after_oor_stays_quiet(dry_conv, monkeypatch):
    from app import db, understand

    async def _fake(text, history=None, draft=None):
        return understand.normalize_understood({"intent": "thanks", "reply_needed": True})

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    c = dry_conv
    db.add_message(c.id, "out", "page", MGR_OOR)
    before = c.bot_texts()
    await c.turn("Дякую")
    assert c.bot_texts() == before


@pytest.mark.asyncio
async def test_ok_after_waitlist_stays_quiet(dry_conv, monkeypatch):
    """Після waitlist-відповіді коротке «Добре» не відкриває later-ack."""
    from app import db, understand

    async def _fake(text, history=None, draft=None):
        return understand.normalize_understood({"intent": "later", "reply_needed": True})

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    c = dry_conv
    db.add_message(c.id, "out", "page", MGR_OOR)
    await c.turn("Якщо зʼявиться — повідомте")
    assert "напишемо" in c.last_bot().lower() or "зʼявиться" in c.last_bot().lower()
    before = c.bot_texts()
    await c.turn("Добре 👌")
    assert c.bot_texts() == before
    assert "коли будете готові" not in " ".join(c.bot_texts()).lower()


@pytest.mark.asyncio
async def test_ai_later_after_oor_does_not_send_ready_ack(dry_conv, monkeypatch):
    from app import db, understand

    async def _fake(text, history=None, draft=None):
        return understand.normalize_understood({"intent": "later", "reply_needed": True})

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    c = dry_conv
    db.add_message(c.id, "out", "page", MGR_OOR)
    before = c.bot_texts()
    await c.turn("Ок")
    assert c.bot_texts() == before


@pytest.mark.asyncio
async def test_real_later_still_gets_soft_ack(dry_conv):
    c = dry_conv
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ]')
    await c.turn("Пізніше замовлю, після зарплати")
    reply = c.last_bot().lower()
    assert "готов" in reply or "зв" in reply or "ок" in reply, c.last_bot()
    assert c.draft().get("pause_sales")


@pytest.mark.asyncio
async def test_hostile_emoji_after_size_ask_not_swallowed(dry_conv):
    """🖕 не має зникати як «пасив» після запиту зросту."""
    c = dry_conv
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ]')
    await c.turn("🖕")
    assert "не турбуватимемо" in c.last_bot().lower() or "зрозуміло" in c.last_bot().lower()
    assert c.draft().get("do_not_contact") or c.draft().get("hostile_muted")
    before = c.bot_texts()
    await c.turn("ще тут?")
    assert c.bot_texts() == before


@pytest.mark.asyncio
async def test_think_later_pauses_sales(dry_conv):
    c = dry_conv
    await c.turn('Хочу замовити\nФлісова кофта ZULU [ olive ]')
    await c.turn("Подумаю")
    reply = c.last_bot().lower()
    assert "готов" in reply or "зв" in reply or "ок" in reply, c.last_bot()
    assert c.draft().get("pause_sales")


@pytest.mark.asyncio
async def test_mixed_decline_with_price_question(dry_conv, monkeypatch):
    """«не цікаво» + ціна → відповідаємо по ціні, не шаблоном decline."""
    from app import understand

    async def _fake(text, history=None, draft=None):
        return understand.normalize_understood({
            "intent": "price",
            "product_query": "BRAVO",
            "reply_needed": True,
        })

    monkeypatch.setattr("app.understand.understand_turn", _fake)
    await dry_conv.turn("не цікаво, яка ціна у BRAVO?")
    assert "грн" in dry_conv.last_bot().lower(), dry_conv.last_bot()


@pytest.mark.asyncio
async def test_compare_still_works(dry_conv):
    await dry_conv.turn("чим альфа відрізняється від браво?")
    assert "bravo" in dry_conv.last_bot().lower() or "браво" in dry_conv.last_bot().lower()


@pytest.mark.asyncio
async def test_price_still_works(dry_conv):
    await dry_conv.turn('яка ціна?\nштани ALPHA olive "Трафик"')
    assert "грн" in dry_conv.last_bot().lower()


@pytest.mark.asyncio
async def test_measures_still_works(dry_conv):
    await dry_conv.turn('Допоможіть підібрати розмір\nштани тактичні BRAVO')
    await dry_conv.turn("175/80")
    assert dry_conv.draft().get("fit_size")
