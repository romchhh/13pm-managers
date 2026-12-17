"""Регресії: BRAVO не губиться після контактів; менеджер у Meta блокує бота."""
from app import draft_ops


def test_manager_order_lock_phrases():
    assert draft_ops.is_manager_order_lock(
        "Вибачте то бот відповідає\nЗамовлення прийняли -\nЗавтра відправимо вам TTH"
    )
    assert draft_ops.is_manager_order_lock("Замовлення прийняли, завтра відправимо")
    assert not draft_ops.is_manager_order_lock("Бачу Штани BRAVO — 2199 грн")
    assert not draft_ops.is_manager_order_lock("Оберіть зручний спосіб оплати")


def test_order_in_progress_with_phone_and_interest():
    assert draft_ops.order_in_progress({
        "phone": "0673679902",
        "interest_product_id": 12,
        "interest_product_name": "Штани BRAVO",
        "fit_size": "L",
    })
    assert not draft_ops.order_in_progress({
        "interest_product_id": 12,
        "fit_size": "L",
    })


def test_ensure_items_from_interest(monkeypatch):
    monkeypatch.setattr(
        "app.draft_ops.db.get_catalog_product",
        lambda pid: {"product_id": pid, "name": "Штани BRAVO", "price": 2199},
    )
    draft = draft_ops.ensure_items_from_interest({
        "interest_product_id": 42,
        "interest_product_name": "Штани BRAVO",
        "fit_size": "L",
    })
    assert draft["items"]
    assert draft["items"][0]["product_id"] == 42
    assert draft["items"][0]["size"] == "L"
    assert draft["items"][0]["name"] == "Штани BRAVO"


def test_recover_bravo_from_bot_history(monkeypatch):
    monkeypatch.setattr(
        "app.draft_ops.inventory.resolve_products",
        lambda blob, limit=3: {
            "products": [
                {"product_id": 7, "name": "Штани ALPHA Softshell", "price": 2699},
                {"product_id": 3, "name": "Штани BRAVO", "price": 2199},
            ]
        },
    )
    history = [
        {"direction": "out", "text": "Бачу Штани BRAVO — 2199 грн👌 Напишіть зріст і вагу"},
        {"direction": "in", "text": "1м 76 см , 98 кг"},
    ]
    draft = draft_ops.recover_interest_from_history(history, {})
    assert draft["interest_product_id"] == 3
    assert "BRAVO" in (draft.get("interest_product_name") or "").upper()


def test_try_order_keeps_bravo_not_need_product(monkeypatch):
    """Контакти після BRAVO → confirm, не «яку модель» / CAT_*."""
    from app import assist

    history = [
        {"direction": "out", "text": "Бачу Штани BRAVO — 2199 грн👌"},
        {"direction": "out", "text": "Можемо оформити відправку. Бажаєте замовити?"},
        {"direction": "in", "text": "Так"},
    ]
    contacts = "Одеса\nПавлик Олег\n0673679902\nНова почта 3 від"

    monkeypatch.setattr(
        "app.draft_ops.db.get_draft",
        lambda _cid: {
            "interest_product_id": 3,
            "interest_product_name": "Штани BRAVO",
            "fit_size": "L",
        },
    )
    monkeypatch.setattr(
        "app.draft_ops.db.get_catalog_product",
        lambda pid: {"product_id": pid, "name": "Штани BRAVO", "price": 2199},
    )
    saved = {}

    def _save(_cid, d):
        saved.update(d)
        return d

    monkeypatch.setattr("app.draft_ops.db.save_draft", _save)
    monkeypatch.setattr("app.assist.db.save_draft", _save)
    monkeypatch.setattr(
        "app.retail.order_recap",
        lambda d, _history=None: f"recap {d.get('interest_product_name')}",
    )

    out = assist.try_order_details_reply({"id": 1}, contacts, history)
    assert out and out.get("handled")
    assert out.get("kind") == "order_confirm"
    assert "BRAVO" in (saved.get("items") or [{}])[0].get("name", "").upper()
    assert out.get("kind") != "order_need_product"
