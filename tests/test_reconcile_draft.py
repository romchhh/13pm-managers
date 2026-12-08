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
