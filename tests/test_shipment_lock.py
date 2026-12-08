"""Не глушити продаж шаблоном «вже відправлено» без ТТН."""
from app import automation, draft_ops, retail


def test_manager_bot_apology_is_lock_not_shipment():
    text = "Вибачте, не звертайте уваги) це бот"
    assert draft_ops.is_manager_order_lock(text)
    assert not automation.is_shipment_message(text)


def test_soft_thanks_is_not_shipment():
    assert not automation.is_shipment_message(
        "Дякуємо за ваше замовлення ✅ Вже готуємо до відправки."
    )


def test_ttn_is_shipment():
    assert automation.is_shipment_message("ТТН 20450123456789")
    assert automation.extract_ttn("Відправлення: 20450123456789") == "20450123456789"


def test_order_fulfilled_needs_ttn_or_flags():
    assert not automation.order_fulfilled({"order_thanks_sent": True})
    assert not automation.order_fulfilled({"ttn_notified": True})
    assert automation.order_fulfilled({"ttn": "20450123456789"})
    assert automation.order_fulfilled({"ttn_notified": True, "shipment_by_manager": True})


def test_size_skip_phrases():
    assert retail.is_size_skip("Не потрібно я в певний у розмірах")
    assert retail.is_size_skip("Знаю розмір, не треба зріст")
    assert not retail.is_size_skip("Хочу куртку WOLFHART")


def test_sale_in_progress_blocks_false_ship():
    hist = [
        {"direction": "out", "sender": "bot", "text": "Напишіть ваш зріст та вагу"},
    ]
    assert automation.sale_in_progress(hist, {"interest_product_id": 1})
    assert automation.sale_in_progress(hist, {})
