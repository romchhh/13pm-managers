"""Антиспам і розумний підбір розміру — регресії зі скарг клієнтів."""
from app import automation, retail, sizing
from app.humanize import should_repeat_icebreaker_nudge


def test_ua_size_64_and_58():
    p = sizing.parse_measurements("64 мій розмір")
    assert p.get("ua_size") == 64
    r = sizing.recommend(ua_size=64)
    assert r.get("out_of_range") is True

    p2 = sizing.parse_measurements("58 роз є у вас?")
    assert p2.get("ua_size") == 58
    r2 = sizing.recommend(ua_size=58)
    assert r2.get("size") == "4XL"


def test_waist_in_phrase():
    p = sizing.parse_measurements("115 в поясі")
    assert p.get("waist_cm") == 115
    p2 = sizing.parse_measurements("188р . Вага 115")
    assert p2.get("height_cm") == 188
    assert p2.get("weight_kg") == 115
    s = sizing.suggest_from_text("188р . Вага 115")
    assert s.get("ok") and s.get("size") == "4XL"


def test_weight_height_out_of_range():
    s = sizing.suggest_from_text("183 ріст", "136 вага")
    assert s.get("out_of_range") is True


def test_stock_ask_letter():
    assert retail.classify_intent("Цікавить куртка WOLFHART, яка ціна і чи є M?") == "stock_ask"
    assert retail.classify_intent("чи є розмір L") == "stock_ask"


def test_followup_not_on_measure_wait():
    assert retail.should_followup({"meta_asked_size": True}) is False
    assert retail.should_followup({"out_of_range_notified": True, "items": [{"id": 1}]}) is False
    assert retail.should_followup({
        "items": [{"product_id": 1, "size": "L"}],
        "fit_size": "L",
    }) is True


def test_icebreaker_nudge_once():
    hist = [
        {"direction": "out", "text": "Напишіть зріст і вагу — підберу розмір"},
        {"direction": "in", "text": "Як підібрати розмір?"},
        {"direction": "in", "text": "Як підібрати розмір?"},
    ]
    # уже питали заміри → nudge вимкнено
    assert should_repeat_icebreaker_nudge(hist, "Як підібрати розмір?") is False

    hist2 = [
        {"direction": "in", "text": "Чи є мій розмір?"},
        {"direction": "in", "text": "Чи є мій розмір?"},
    ]
    assert should_repeat_icebreaker_nudge(hist2, "Чи є мій розмір?") is True
    hist3 = hist2 + [{"direction": "in", "text": "Чи є мій розмір?"}]
    assert should_repeat_icebreaker_nudge(hist3, "Чи є мій розмір?") is False


def test_cta_kind_size():
    assert automation.cta_kind("Напишіть зріст і вагу — підберу") == "size_ask"
    assert automation.cta_kind("Підкажіть, чи актуально ще?") == "followup"
