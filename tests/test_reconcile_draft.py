"""Самовідновлення чернетки: WOLFHART + L + контакти без Softshell/XL/Копия."""
from app import draft_ops, inventory, retail
from app.assist import extract_phone, extract_recipient_name, is_bad_recipient_name


AD = 'WOLFHART   "WOLFHART   "Трафик" 26.10 30-45 М  FB" 26.10 25-45 М — Копия'
CONTACTS = """Ходаковський Сергій Володимирович 
0979671555
м.Рівне
Нова пошта номер32"""


def test_full_wolfhart_l_flow_heals_softshell_xl_kopiya():
    history = [
        {"direction": "in", "text": "Хочу замовити вже зараз"},
        {"direction": "in", "text": AD},
        {"direction": "in", "text": "Допоможіть підібрати розмір"},
        {"direction": "out", "text": "Надішліть зріст і вагу"},
        {"direction": "in", "text": "Куртку"},
        {"direction": "in", "text": "Мій зріст 171, вага 88"},
        {"direction": "out", "text": "Так, перевірили — розмір XL є в наявності"},
        {"direction": "in", "text": "Я думаю L"},
        {"direction": "in", "text": "Штани не підходять. А куртку замовляю."},
        {"direction": "in", "text": CONTACTS},
    ]
    # Як у проді: помилково Softshell XL + «Копия»
    dirty = {
        "interest_product_id": 28,
        "interest_product_name": "Куртка 13PM SOFTSHELL без шеврону",
        "fit_size": "XL",
        "size_source": "measured",
        "items": [{
            "product_id": 28,
            "name": "Куртка 13PM SOFTSHELL без шеврону",
            "size": "XL",
            "price": 2999,
            "quantity": 1,
        }],
        "name": "Копия\nДопоможіть",
        "phone": "38026103045",  # сміття з реклами
        "delivery_raw": CONTACTS,
    }
    healed = draft_ops.reconcile_draft(dirty, history, inbound_text=CONTACTS)
    name = (healed.get("interest_product_name") or "").upper()
    item_name = ((healed.get("items") or [{}])[0].get("name") or "").upper()
    assert "WOLFHART" in name or "WOLFHART" in item_name
    assert "SOFTSHELL" not in item_name or "WOLFHART" in item_name
    assert healed.get("fit_size") == "L"
    assert (healed.get("items") or [{}])[0].get("size") == "L"
    assert not is_bad_recipient_name(healed.get("name"))
    assert "Ходаковський" in (healed.get("name") or "")
    assert healed.get("phone") == "380979671555"

    recap = retail.order_recap(dirty, history)
    assert "WOLFHART" in recap.upper()
    assert "розмір L" in recap
    assert "Копия" not in recap
    assert "SOFTSHELL" not in recap.upper() or "WOLFHART" in recap.upper()


def test_customer_size_beats_measured():
    d = draft_ops.reconcile_draft(
        {
            "fit_size": "XL",
            "size_source": "measured",
            "interest_product_id": 30,
            "interest_product_name": "WOLFHART без шевронів",
            "items": [{"product_id": 30, "name": "WOLFHART без шевронів", "size": "XL", "price": 5299}],
        },
        [{"direction": "in", "text": "Я думаю L"}],
        inbound_text="Можливо L",
    )
    assert d["fit_size"] == "L"
    assert d["items"][0]["size"] == "L"
    assert d.get("size_source") == "customer"


def test_stock_question_not_size_preference():
    assert inventory.extract_size_preference("чи є розмір L") is None
    assert inventory.extract_size_preference("Я думаю L") == "L"


def test_phone_not_from_ad():
    assert extract_phone(AD) is None
    assert extract_phone(CONTACTS) == "380979671555"
    assert extract_recipient_name(CONTACTS) == "Ходаковський Сергій Володимирович"


WOLFHART_WELCOME = (
    "Вітаю, Деніс!\n"
    "Новинка від бренду 13РМ. зимова куртка WOLFHART\n"
    "[black] •\n"
    "Щоб правильно підібрати розмір, напишіть, будь ласка, "
    "ваш зріст і вагу - і ми швидко підкажемо оптимальний варіант"
)

FLEECE_WELCOME = (
    "Вітаю, Сергей! 👋 Спеціальна пропозиція флісова кофта BLUE для ДСНС - 1.799 ₴\n"
    "Щоб правильно підібрати розмір, напишіть, будь ласка, ваш зріст і вагу"
)


def test_stale_ripstop_upgraded_by_wolfhart_meta_out():
    """Баг: «Яка ціна?» після реклами WOLFHART відповідав кепкою RipStop 499."""
    stale = {
        "interest_product_id": 46,
        "interest_product_name": "Кепка RipStop — Койот",
        "fit_size": "L",
        "meta_asked_size": True,
    }
    history = [
        {"direction": "out", "sender": "page", "text": WOLFHART_WELCOME},
        {"direction": "in", "text": "Яка ціна?"},
    ]
    healed = draft_ops.reconcile_draft(stale, history, inbound_text="Яка ціна?")
    name = (healed.get("interest_product_name") or "").upper()
    assert "WOLFHART" in name
    assert "RIPSTOP" not in name and "КЕПК" not in name
    assert healed.get("interest_product_id") != 46


def test_stale_ripstop_upgraded_by_fleece_meta_out():
    stale = {
        "interest_product_id": 46,
        "interest_product_name": "Кепка RipStop — Койот",
        "meta_asked_size": True,
    }
    history = [
        {"direction": "out", "sender": "page", "text": FLEECE_WELCOME},
        {"direction": "in", "text": "Допоможіть підібрати розмір"},
    ]
    healed = draft_ops.reconcile_draft(stale, history, inbound_text="Допоможіть підібрати розмір")
    name = (healed.get("interest_product_name") or "").lower()
    assert "фліс" in name or "дснс" in name or "кофт" in name
    assert healed.get("interest_product_id") != 46


def test_absorb_page_echo_upgrades_stale_cap(monkeypatch):
    from app import automation

    saved = {}

    monkeypatch.setattr(
        "app.automation.db.get_draft",
        lambda _cid: {
            "interest_product_id": 46,
            "interest_product_name": "Кепка RipStop — Койот",
            "fit_size": "L",
        },
    )
    monkeypatch.setattr(
        "app.automation.db.save_draft",
        lambda _cid, d: saved.update(d) or d,
    )
    out = automation.absorb_page_echo(1, WOLFHART_WELCOME)
    name = (out.get("interest_product_name") or saved.get("interest_product_name") or "").upper()
    assert "WOLFHART" in name
    assert out.get("meta_asked_size") is True


def test_absorb_alpha_softshell_welcome_not_plain_alpha(monkeypatch):
    from app import automation

    saved = {}
    monkeypatch.setattr("app.automation.db.get_draft", lambda _cid: {})
    monkeypatch.setattr(
        "app.automation.db.save_draft",
        lambda _cid, d: saved.update(d) or d,
    )
    welcome = (
        "Вітаю, Сергей! 👋 Новинка від бренду 13PM. Штани ALPHA Softshell [ на флісі ]\n"
        "Підкажіть свій зріст і вагу — підберу ідеальний розмір за 30 секунд"
    )
    out = automation.absorb_page_echo(1, welcome)
    name = (out.get("interest_product_name") or saved.get("interest_product_name") or "").lower()
    assert "softshell" in name
    assert "олива" not in name


def test_softshell_not_overwritten_by_old_wolfhart_in_history():
    """Свідомий Softshell не має відкочуватись до старої реклами WOLFHART у історії."""
    history = [
        {"direction": "out", "text": WOLFHART_WELCOME},
        {"direction": "in", "text": "Хочу softshell"},
        {"direction": "out", "text": "Бачу Куртка 13PM SOFTSHELL — 2999 грн👌 Напишіть зріст і вагу"},
        {"direction": "in", "text": "Яка ціна?"},
    ]
    draft = {
        "interest_product_id": 71,
        "interest_product_name": "Куртка 13PM SOFTSHELL",
    }
    healed = draft_ops.reconcile_draft(draft, history, inbound_text="Яка ціна?")
    name = (healed.get("interest_product_name") or "").upper()
    assert "SOFTSHELL" in name
    assert "WOLFHART" not in name


def test_alpha_pants_not_bumped_to_softshell_by_bot_card():
    """Звичайні ALPHA не апгрейдяться до Softshell лише через картку в out (без нової реклами)."""
    history = [
        {
            "direction": "out",
            "text": "ALPHA Softshell — функціональні штани для активного використання.",
        },
        {"direction": "in", "text": "Яка ціна?"},
    ]
    draft = {
        "interest_product_id": 12,
        "interest_product_name": "Штани ALPHA — Олива",
    }
    healed = draft_ops.reconcile_draft(draft, history, inbound_text="Яка ціна?")
    name = (healed.get("interest_product_name") or "").upper()
    assert "ALPHA" in name
    # без маркера реклами — лишаємо звичайні ALPHA
    assert "SOFTSHELL" not in name


def test_alpha_softshell_ad_not_downgraded_to_plain_alpha():
    """Чат 3124/3262: реклама ALPHA Softshell не має стати звичайними ALPHA 1999."""
    history = [
        {"direction": "in", "text": "🟩 Продажи  крісмас сейл  Альфа софтшел_Group_1_Image OPEN_THREAD"},
        {
            "direction": "out",
            "sender": "page",
            "text": "Вітаю! Новинка від бренду 13PM. Штани ALPHA Softshell [ на флісі ]\nПідкажіть зріст і вагу",
        },
        {"direction": "in", "text": "Рост 175 вес 75\n🟩 Продажи  крісмас сейл  Альфа софтшел_Group_1_Image"},
        {"direction": "in", "text": "Цена"},
    ]
    dirty = {
        "interest_product_id": 21,
        "interest_product_name": "Штани ALPHA — Олива",
        "color_pref": "олива",
        "fit_size": "M",
        "items": [{"product_id": 21, "name": "Штани ALPHA — Олива", "price": 1999, "size": "M"}],
    }
    healed = draft_ops.reconcile_draft(dirty, history, inbound_text="Цена")
    name = (healed.get("interest_product_name") or "").lower()
    assert "softshell" in name
    item = (healed.get("items") or [{}])[0]
    assert "softshell" in (item.get("name") or "").lower()
    assert item.get("price") == 2499 or healed.get("interest_product_id") in (62, 66)


def test_winter_jacket_ad_heals_softshell_jacket():
    """Чат 3191: «Зимова куртка» + welcome WOLFHART не має лишати куртку Softshell."""
    history = [
        {"direction": "in", "text": "🟩 Продажи  крісмас сейл  Зимова куртка OPEN_THREAD"},
        {
            "direction": "out",
            "sender": "page",
            "text": WOLFHART_WELCOME,
        },
        {"direction": "in", "text": "яка ціна? | 🟩 Продажи  крісмас сейл  Зимова куртка"},
    ]
    dirty = {
        "interest_product_id": 71,
        "interest_product_name": "Куртка 13PM SOFTSHELL",
    }
    healed = draft_ops.reconcile_draft(
        dirty, history, inbound_text="яка ціна? | 🟩 Продажи  крісмас сейл  Зимова куртка"
    )
    name = (healed.get("interest_product_name") or "").upper()
    assert "WOLFHART" in name
    assert "SOFTSHELL" not in name
