"""LP-CRM: нормалізація товарів, розміри, merge."""
from app.crm import merge_size_variants, normalize_crm_product
from app.inventory import normalize_size


def test_normalize_size_xxl_alias():
    assert normalize_size("XXL") == "2XL"
    assert normalize_size("2XL") == "2XL"
    assert normalize_size("ххл") == "2XL"


def test_normalize_crm_product_subs():
    raw = {
        "id": "14",
        "name": "Штани BRAVO чорні",
        "price": "2199.00",
        "quantity": "111",
        "reserved": "0",
        "category_id": "7",
        "status": "1",
        "model": "BRAVO",
        "subs": [
            {"sub_id": "6", "name": "S", "quantity": "5", "reserved": "0"},
            {"sub_id": "7", "name": "M", "quantity": "18", "reserved": "0"},
            {"sub_id": "10", "name": "2XL", "quantity": "18", "reserved": "1"},
            {"sub_id": "8", "name": "L", "quantity": "16", "reserved": "0"},
        ],
    }
    p = normalize_crm_product(raw, category_name="Штани")
    assert p is not None
    assert p["id"] == 14
    assert p["name"] == "Штани BRAVO чорні"
    assert [s["label"] for s in p["sizes"]] == ["S", "M", "L", "2XL"]
    assert p["facts"]["sub_map"]["M"] == 7
    assert p["facts"]["sub_map"]["2XL"] == 10
    # 2XL: 18 - 1 reserved
    assert next(s for s in p["sizes"] if s["label"] == "2XL")["stock"] == 17
    assert p["stock"] == 5 + 18 + 16 + 17


def test_merge_keeps_sub_map():
    raw = {
        "id": "14",
        "name": "Штани BRAVO чорні",
        "price": "2199",
        "quantity": "40",
        "status": "1",
        "subs": [
            {"sub_id": "6", "name": "S", "quantity": "5"},
            {"sub_id": "7", "name": "M", "quantity": "18"},
            {"sub_id": "10", "name": "2XL", "quantity": "17"},
        ],
    }
    p = normalize_crm_product(raw, category_name="Штани")
    merged = merge_size_variants([p])
    assert len(merged) == 1
    assert merged[0]["facts"]["sub_map"]["M"] == 7
    assert set(merged[0]["facts"]["size_map"]) >= {"S", "M", "2XL"}
    assert [s["label"] for s in merged[0]["sizes"]] == ["S", "M", "2XL"]


def test_merge_separate_size_skus():
    rows = [
        normalize_crm_product({"id": 1, "name": "BRAVO S", "price": 100, "quantity": 3, "status": "1"}),
        normalize_crm_product({"id": 2, "name": "BRAVO M", "price": 100, "quantity": 0, "status": "1"}),
        normalize_crm_product({"id": 3, "name": "BRAVO L", "price": 100, "quantity": 5, "status": "1"}),
    ]
    merged = merge_size_variants(rows)
    assert len(merged) == 1
    assert merged[0]["name"] == "BRAVO"
    labels = {s["label"]: s["stock"] for s in merged[0]["sizes"]}
    assert labels == {"S": 3, "M": 0, "L": 5}
    assert merged[0]["facts"]["size_map"]["M"] == 2
