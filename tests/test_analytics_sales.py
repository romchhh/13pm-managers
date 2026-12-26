"""Дашборд: закриті замовлення, CRM і прийняті оплати."""
from app import db


def test_analytics_counts_closed_orders_crm_and_payments():
    db.init_db()
    before = db.get_analytics(30)["kpis"]

    closed, _ = db.upsert_conversation("facebook", "analytics-closed-1")
    db.add_message(
        closed["id"],
        "out",
        "bot",
        "Перевіримо замовлення:\n• Штани BRAVO, розмір L — 1899 грн",
    )
    db.save_draft(closed["id"], {"order_confirmed": True, "items": [{"name": "Штани BRAVO"}]})

    crm_paid, _ = db.upsert_conversation("instagram", "analytics-crm-paid-1")
    db.add_message(crm_paid["id"], "out", "bot", "Замовлення підтвердили ✅\nОберіть оплату 👌")
    db.add_message(crm_paid["id"], "out", "bot", "Оплату отримали ✅ Замовлення створено. Передали в CRM і на Нову пошту.")
    db.save_draft(
        crm_paid["id"],
        {
            "order_confirmed": True,
            "payment_notified": "full",
            "payment_status": "success",
            "paid_notified": True,
            "crm_sent": True,
            "crm_id": "crm-1",
        },
    )

    after = db.get_analytics(30)["kpis"]
    assert after["orders_closed"] == before["orders_closed"] + 2
    assert after["orders_recap"] == before["orders_recap"] + 1
    assert after["orders_confirmed"] == before["orders_confirmed"] + 2
    assert after["crm_added"] == before["crm_added"] + 1
    assert after["payments_accepted"] == before["payments_accepted"] + 1
    assert after["payment_choices"] == before["payment_choices"] + 1


def test_analytics_cod_counts_as_payment_only_after_crm():
    db.init_db()
    before = db.get_analytics(7)["kpis"]

    pending, _ = db.upsert_conversation("facebook", "analytics-cod-pending")
    db.save_draft(pending["id"], {"order_confirmed": True, "payment_notified": "cod"})

    done, _ = db.upsert_conversation("facebook", "analytics-cod-crm")
    db.save_draft(
        done["id"],
        {"order_confirmed": True, "payment_notified": "cod", "crm_sent": True, "crm_id": "crm-cod"},
    )

    after = db.get_analytics(7)["kpis"]
    assert after["payment_choices"] == before["payment_choices"] + 2
    assert after["crm_added"] == before["crm_added"] + 1
    assert after["payments_accepted"] == before["payments_accepted"] + 1
