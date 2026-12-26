"""Alpha ≠ Softshell: регресії вибору моделі з каталогу."""
from app import inventory


def test_alpha_not_softshell():
    for q in ("альфа", "альфу", "alpha", "штани alpha"):
        rows = inventory.resolve_products(q, limit=5).get("products") or []
        assert rows, f"каталог має містити ALPHA для {q!r}"
        name = (rows[0].get("name") or "").lower()
        assert "alpha" in name
        assert "softshell" not in name, f"{q!r} → {rows[0].get('name')}"


def test_ad_label_alpha_softshell_not_plain_alpha():
    for q in (
        "Альфа софтшел",
        "🟩 Продажи  крісмас сейл  Альфа софтшел_Group_1_Image",
        "Штани ALPHA Softshell [ на флісі ]",
    ):
        rows = inventory.resolve_products(q, limit=5).get("products") or []
        pick = inventory.pick_best_product(q, rows)
        assert pick, q
        name = (pick.get("name") or "").lower()
        assert "softshell" in name and "alpha" in name, (q, pick.get("name"))
        assert pick.get("price") == 2499


def test_winter_jacket_label_is_wolfhart_not_softshell():
    for q in (
        "Зимова куртка",
        "яка ціна? 🟩 Продажи  крісмас сейл  Зимова куртка",
        "зимова куртка WOLFHART",
    ):
        keys = inventory.detected_model_keys(q)
        assert "wolfhart" in keys, (q, keys)
        rows = inventory.resolve_products(q, limit=5).get("products") or []
        pick = inventory.pick_best_product(q, rows)
        assert pick, q
        name = (pick.get("name") or "").upper()
        assert "WOLFHART" in name, (q, pick.get("name"))
        assert "SOFTSHELL" not in name


def test_alpha_softshell_when_asked():
    rows = inventory.resolve_products("alpha softshell", limit=5).get("products") or []
    assert rows
    name = (rows[0].get("name") or "").lower()
    assert "alpha" in name and "softshell" in name


def test_softshell_prefers_jacket():
    rows = inventory.resolve_products("софтшел", limit=5).get("products") or []
    assert rows
    name = (rows[0].get("name") or "").lower()
    assert "softshell" in name
    assert "alpha" not in name or "курт" in name


def test_pick_best_skips_softshell_for_plain_alpha():
    fake = [
        {"product_id": 62, "name": "Штани ALPHA Softshell — утеплена модель"},
        {"product_id": 21, "name": "Штани ALPHA — Олива"},
        {"product_id": 71, "name": "Куртка 13PM SOFTSHELL"},
    ]
    for q in ("хочу альфу", "альфа", "беру Alpha"):
        pick = inventory.pick_best_product(q, fake)
        assert pick and pick["product_id"] == 21, q


def test_zulu_black_not_bez_kapyushonu_and_color_switch():
    """Olive → чорна: звичайна ZULU чорна, не «без капюшону»; 2XL є."""
    from app import agent

    rows = inventory.resolve_products("ZULU чорний", limit=8).get("products") or []
    assert rows
    pick = inventory.pick_best_product("ZULU чорний", rows)
    assert pick
    name = (pick.get("name") or "").lower()
    assert "zulu" in name or "зулу" in name
    assert "чорн" in name
    assert "без капюш" not in name

    d = {
        "interest_product_id": 72,
        "interest_product_name": "Флісова кофта ZULU — Олива (Сота)",
        "fit_size": "2XL",
        "size_source": "customer",
        "items": [{
            "product_id": 72,
            "name": "Флісова кофта ZULU — Олива (Сота)",
            "size": "2XL",
            "price": 1599,
            "quantity": 1,
        }],
    }
    switched = agent._maybe_switch_color_sku(d, "Чорна !!! 2xxl (56розмір)")
    assert switched.get("interest_product_id") == 65
    assert "чорн" in (switched.get("interest_product_name") or "").lower()
    assert "без капюш" not in (switched.get("interest_product_name") or "").lower()
    stock = inventory._local_size_stock(65, "2XL", 1)
    assert stock and stock.get("can_order") is True
