"""Alpha ≠ Softshell: регресії вибору моделі з каталогу."""
from app import inventory


def test_alpha_not_softshell():
    for q in ("альфа", "альфу", "alpha", "штани alpha"):
        rows = inventory.resolve_products(q, limit=5).get("products") or []
        assert rows, f"каталог має містити ALPHA для {q!r}"
        name = (rows[0].get("name") or "").lower()
        assert "alpha" in name
        assert "softshell" not in name, f"{q!r} → {rows[0].get('name')}"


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
