"""Крос-сейл не пропонує штани до штанів; follow-up мовчить, коли розміру немає."""
from app import retail, sizing
from app.agent import _SHOW_OPTIONS
from app.assist import _NO_FOLLOWUP_OUT


def test_glued_weight_is_not_truncated():
    fit = sizing.suggest_from_text("197 зріст вага140")
    assert fit["parsed"]["height_cm"] == 197
    assert fit["parsed"]["weight_kg"] == 140
    assert fit.get("out_of_range") is True
    assert fit.get("size") is None


def test_glued_height_weight_and_waist_not_size_s():
    fit = sizing.suggest_from_text("Зріст180, вага150, пояс 170 см")
    assert fit["parsed"]["height_cm"] == 180
    assert fit["parsed"]["weight_kg"] == 150
    assert fit["parsed"]["waist_cm"] == 170
    assert fit.get("out_of_range") is True
    assert fit.get("size") is None


def test_spaced_weight_still_parses():
    fit = sizing.suggest_from_text("зріст 170 см вага 70 кг")
    assert fit["parsed"]["weight_kg"] == 70
    assert fit.get("size") == "S"


def test_softshell_pants_cross_sell_jacket_not_pants():
    q = retail.complementary_query("Штани ALPHA Softshell — утеплена модель")
    assert q == "куртка"
    phrase = retail.cross_sell_nudge({
        "items": [{"name": "Штани ALPHA Softshell — утеплена модель", "size": "S"}],
    })
    assert phrase and "куртк" in phrase.lower()
    assert "показати 2 варіанти" in phrase.lower()


def test_jacket_still_cross_sells_pants():
    assert retail.complementary_query("Куртка 13PM SOFTSHELL") == "штани"
    assert retail.complementary_query("Куртка WOLFHART з шевронами") == "штани"


def test_show_options_is_not_order_yes():
    assert _SHOW_OPTIONS.search("Так покажіть")
    assert _SHOW_OPTIONS.search("покажіть варіанти")
    assert not _SHOW_OPTIONS.search("Так")
    assert not _SHOW_OPTIONS.search("покажіть фото")


def test_no_followup_after_no_size():
    assert not retail.should_followup({
        "interest_product_id": 21,
        "stock_ok": False,
        "items": [{"name": "Штани ALPHA"}],
    })
    assert not retail.should_followup({
        "interest_product_id": 21,
        "out_of_range_notified": True,
    })
    text = (
        "Зараз в наявності максимум 4XL. Для ваших параметрів він може бути малий. "
        "Можу передати менеджеру, щоб сповістив, коли зʼявляться більші розміри."
    )
    assert _NO_FOLLOWUP_OUT.search(text)
    assert _NO_FOLLOWUP_OUT.search("Підкажіть, чи актуально ще? Можу допомогти з розміром")
