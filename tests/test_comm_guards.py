"""Антиспам і розумний підбір розміру — регресії зі скарг клієнтів."""
from app import automation, retail, sizing
from app.humanize import should_repeat_icebreaker_nudge


def test_size_fit_feedback_xl_too_big():
    from app.inventory import extract_size_preference

    fb = retail.size_fit_feedback("Xl думаю будет большая", current_size="XL")
    assert fb and fb["direction"] == "down"
    assert fb["from_size"] == "XL"
    assert fb["to_size"] == "L"
    assert extract_size_preference("Xl думаю будет большая") is None
    assert extract_size_preference("XL") == "XL"


def test_understood_json_canonicalizes_messy_turn():
    from app import understand

    u = understand.normalize_understood({
        "intent": "measurements",
        "height_cm": "170",
        "weight_kg": 88,
        "compare": [],
    })
    assert u["ok"] and u["height_cm"] == 170 and u["weight_kg"] == 88
    canon = understand.canonicalize_inbound("півтора сімдесят і вісімдесят вісім", u)
    parsed = sizing.parse_measurements(canon)
    assert parsed.get("complete")
    assert understand.situation_from_intent("decline_price") == "price_decline"
    assert understand.situation_from_intent("unclear") is None


def test_messy_meter_weight_formats():
    p = sizing.parse_measurements("1.70/88")
    assert p.get("height_cm") == 170 and p.get("weight_kg") == 88
    p2 = sizing.parse_measurements("1.67.  106кг.")
    assert p2.get("height_cm") == 167 and p2.get("weight_kg") == 106
    p3 = sizing.parse_measurements("Зріст 1м82см вага 145кг")
    assert p3.get("height_cm") == 182 and p3.get("weight_kg") == 145
    s = sizing.suggest_from_text("Зріст 1м82см вага 145кг")
    assert s.get("out_of_range") is True


def test_price_only_query_does_not_resolve_charlie():
    from app import inventory

    rows = inventory.resolve_products("1599, зараз діють знижки новорічні", limit=3).get("products") or []
    assert rows == []


def test_compare_alpha_bravo_intent():
    t = "У вас ж штани Альфа, та Браво, а чим вони відрізняються і які будут кращі?"
    assert retail.classify_intent(t) == "compare"


def test_pension_fund_is_not_price_decline():
    from app.humanize import inbound_situation

    assert inbound_situation("Україна пенсійний фонд") is None
    assert inbound_situation("вибачте але мені дорого") == "price_decline"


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


def test_ad_traffic_not_order_details():
    from app.assist import looks_like_order_details, try_order_details_reply

    ad = (
        'WOLFHART   "WOLFHART   "Трафик" 26.10 30-45 М  FB" '
        "26.10 25-45 М — Копия\nДопоможіть підібрати розмір"
    )
    assert looks_like_order_details(ad) is False
    assert looks_like_order_details("Хочу замовити вже зараз") is False
    # справжні контакти — так
    real = "Шевченко Іван Петрович\n+380991112233\nКиїв, відділення 12"
    assert looks_like_order_details(real) is True


def test_absorb_wolfhart_from_ad_label():
    from app.draft_ops import absorb_product_mention

    d = absorb_product_mention({}, 'WOLFHART "Трафик" 26.10 30-45 М FB')
    assert d.get("interest_product_id")
    assert "WOLFHART" in (d.get("interest_product_name") or "").upper() or "вольф" in (
        d.get("interest_product_name") or ""
    ).lower()


def test_recipient_name_not_kopiya():
    from app.assist import extract_recipient_name, is_bad_recipient_name
    from app.retail import order_recap

    assert is_bad_recipient_name("Копия\nДопоможіть") is True
    assert is_bad_recipient_name("Копия Допоможіть") is True
    real = """Ходаковський Сергій Володимирович 
0979671555
м.Рівне
Нова пошта номер32"""
    assert extract_recipient_name(real) == "Ходаковський Сергій Володимирович"
    recap = order_recap({
        "items": [{"name": "Куртка 13PM SOFTSHELL", "size": "XL", "price": 2999}],
        "name": "Копия\nДопоможіть",
        "phone": "380979671555",
        "delivery_raw": real,
    })
    assert "Ходаковський" in recap
    assert "Копия" not in recap


def test_size_preference_overrides_fit():
    from app.inventory import extract_size_preference
    from app.retail import order_recap

    assert extract_size_preference("Я думаю L") == "L"
    assert extract_size_preference("Можливо L") == "L"
    assert extract_size_preference("Розмір L відправимо") == "L"
    assert extract_size_preference("L") == "L"
    assert extract_size_preference('WOLFHART "Трафик" 26.10 30-45 М FB') is None
    # recap бере fit_size, не застарілий XL в items
    recap = order_recap({
        "items": [{"name": "WOLFHART без шевронів", "size": "XL", "price": 5299}],
        "fit_size": "L",
        "name": "Ходаковський Сергій Володимирович",
        "phone": "380979671555",
        "delivery_raw": "м.Рівне\nНова пошта номер32",
    })
    assert "розмір L" in recap
    assert "XL" not in recap


def test_repair_softshell_to_wolfhart():
    from app.draft_ops import repair_softshell_vs_named_model

    history = [
        {
            "direction": "in",
            "text": 'WOLFHART "Трафик" 26.10 30-45 М FB',
        },
        {"direction": "in", "text": "Куртку"},
        {"direction": "in", "text": "А куртку замовляю."},
    ]
    draft = repair_softshell_vs_named_model(
        {
            "interest_product_id": 28,
            "interest_product_name": "Куртка 13PM SOFTSHELL без шеврону",
            "fit_size": "L",
            "items": [{
                "product_id": 28,
                "name": "Куртка 13PM SOFTSHELL без шеврону",
                "size": "XL",
                "price": 2999,
            }],
        },
        history,
    )
    assert "WOLFHART" in (draft.get("interest_product_name") or "").upper()
    assert "SOFTSHELL" not in (draft.get("items") or [{}])[0].get("name", "").upper()
    assert draft["items"][0]["size"] == "L" or draft.get("fit_size") == "L"


def test_manager_sales_echo_not_automated():
    from app import automation

    assert automation.is_live_manager_echo("🟩 Продажи   штани ALPHA") is True
    assert automation.is_automated_page_echo("🟩 Продажи   штани ALPHA") is False
    # Meta-like size ask — авто, не менеджер
    meta_ask = (
        "З радістю допоможу 👍\n"
        "Напишіть ваш зріст і вагу — підберу розмір, щоб сів ідеально\n"
        "Відповім одразу ⚡"
    )
    assert automation.is_automated_page_echo(meta_ask) is True
    assert automation.cta_kind(meta_ask) == "size_ask"


def test_no_second_size_ask_after_outbound():
    from app import automation

    hist = [
        {"direction": "in", "text": "Допоможіть підібрати розмір", "created_at": 100},
        {
            "direction": "out",
            "sender": "bot",
            "text": "З радістю допоможу 👍 Напишіть ваш зріст і вагу — підберу розмір",
            "created_at": 110,
        },
        {"direction": "out", "sender": "page", "text": "🟩 Продажи штани ALPHA", "created_at": 120},
    ]
    assert automation.recently_asked_measurements(hist) is True
    assert automation.page_or_manager_replied_after_inbound(hist) is True
    assert automation.is_live_manager_echo("🟩 Продажи штани ALPHA") is True


def test_parse_messy_height_weight():
    """«164,.,78» / «175вес 90» з чату — не має ламати парсер і зациклювати nudge."""
    for raw in ("164,.,78", "164,78", "164..78", "164,.78"):
        p = sizing.parse_measurements(raw)
        assert p.get("height_cm") == 164, raw
        assert p.get("weight_kg") == 78, raw
        assert p.get("complete") is True, raw
    for raw in ("175вес 90", "175 вес 90", "175 вес90"):
        p = sizing.parse_measurements(raw)
        assert p.get("height_cm") == 175, raw
        assert p.get("weight_kg") == 90, raw
        assert p.get("complete") is True, raw
    assert sizing.parse_measurements("Обхват талії 104").get("waist_cm") == 104


def test_parse_height_dash_weight_140_not_40():
    """Баг: «зріст-180см.;вага-140 кг.» парсилось як 180/40 → розмір S."""
    for raw in (
        "зріст-180см.;вага-140 кг.",
        "зріст-180см.;вага-140 кг",
        "180см 140кг",
        "зріст 180 вага 140",
        "180 140",
    ):
        p = sizing.parse_measurements(raw)
        assert p.get("height_cm") == 180, raw
        assert p.get("weight_kg") == 140, (raw, p)
        r = sizing.suggest_from_text(raw)
        assert r.get("out_of_range") is True, (raw, r)
        assert r.get("size") is None, (raw, r)


def test_oversized_ua_64_66_question():
    q = "Коли ви пошиєте великі розміри такі як 64-66 ?"
    hit = sizing.oversized_size_question(q)
    assert hit and hit.get("out_of_range")
    assert "4XL" in (hit.get("say") or "") or "60" in (hit.get("say") or "")


def test_size_letter_potribna_and_order_decline():
    from app.inventory import extract_size_preference
    from app.humanize import inbound_situation, off_topic_redirect

    assert extract_size_preference("Потрібна s") == "S"
    assert extract_size_preference("Потрібна S") == "S"
    assert inbound_situation("Ні") == "order_decline"
    assert retail.classify_intent("Можно попросить ФОТКУ ? СПАСИБО") == "photo_ask"
    # Ніч 14.12: «Это твой сын?» при BRAVO у чернетці → оформлення. Має бути мʼякий редірект.
    assert off_topic_redirect(
        "Это твой сын ?",
        [],
        {"interest_product_id": 3, "fit_size": "3XL"},
    )
    # «Дякую, цікавить темно синій» — не soft_ack / не закривати діалог
    assert inbound_situation("Дякую, цікавить лише темно синій колір") is None


def test_np_city_not_from_surname():
    from app.agent import _np_city_query_from_raw, _NP_WH_NUM

    raw = "Зінченко Максим Костянтинович, 0669992128, м. Херсон, відділення нової пошти 24"
    assert _np_city_query_from_raw(raw, {"name": "Зінченко Максим Костянтинович"}) == "Херсон"
    m = _NP_WH_NUM.search(raw)
    assert m and "24" in m.groups()


def test_order_recap_strips_name_phone_from_oneline_delivery():
    from app import retail, style

    recap = retail.order_recap({
        "items": [{"name": "Куртка WOLFHART без шевронів", "size": "S", "price": 4999}],
        "fit_size": "S",
        "name": "Зінченко Максим Костянтинович",
        "phone": "380669992128",
        "delivery_raw": (
            "Зінченко Максим Костянтинович, 0669992128, м. Херсон, відділення нової пошти 24"
        ),
    })
    assert recap.count("Зінченко Максим Костянтинович") == 1
    assert "Херсон" in recap and "24" in recap
    assert "ПІБ" not in style.size_ok("M", with_product=True)


def test_followup_skips_when_contacts_already_in_draft():
    """Після recap+PAY_COD не просити ПІБ знову, якщо контакти вже є."""
    from app import retail

    full = {
        "items": [{"product_id": 73, "size": "S", "name": "WOLFHART"}],
        "fit_size": "S",
        "phone": "380669992128",
        "name": "Зінченко Максим Костянтинович",
        "delivery_raw": "м. Херсон, відділення нової пошти 24",
        "order_confirmed": True,
    }
    assert retail.should_followup(full) is False
    assert retail.should_followup({**full, "needs_np_manual": True}) is False
    # Без контактів — follow-up ок
    assert retail.should_followup({
        "items": [{"product_id": 73, "size": "S"}],
        "fit_size": "S",
        "stock_ok": True,
    }) is True


def test_size_exchange_detectors():
    assert retail.is_post_order_opener("заказывала у вас костюм полностью")
    assert retail.is_size_exchange("обмен,,мы не угадали с размером")
    assert retail.is_size_exchange(
        "Вы мне прислали костюм размер L..., нужен размер больше"
    )
    assert retail.received_size_letter(
        "Вы мне прислали костюм размер L..., нужен размер больше"
    ) == "L"
    assert retail.exchange_size_direction("нужен размер больше") == "up"
    assert sizing.next_size_up("L") == "XL"
    # кирилиця М, опечатка «оомен», «как сделать»
    assert retail.exchange_target_size("обмен на размер М") == "M"
    assert retail.exchange_target_size(
        "Мне нужно оформить обмен на размер М\nКак это сделать??"
    ) == "M"


def test_letter_beats_ua56_and_2xxl_typo():
    """Ivan/ZULU: «Розмір 56 (xxl)» і «2xxl» не мають ставати 3XL."""
    from app.inventory import extract_size, extract_size_preference, normalize_size
    from app.humanize import inbound_situation, waitlist_reply

    assert normalize_size("2XXL") == "2XL"
    assert normalize_size("2ххл") == "2XL"
    assert extract_size("2xxl") == "2XL"
    assert extract_size_preference("Розмір 56 (xxl)") == "2XL"
    assert extract_size_preference("Чорна !!! 2xxl (56розмір)") == "2XL"
    s = sizing.suggest_from_text("Розмір 56 (xxl)")
    assert s.get("size") == "2XL"
    assert sizing.recommend(ua_size=56).get("size") == "2XL"
    assert inbound_situation("Ок тоді очікую на чорну") == "waitlist"
    assert inbound_situation("🖕🖕🖕") == "hostile"
    assert "чорний" in waitlist_reply({"color_pref": "чорний"})
    assert "не оформлюємо" in waitlist_reply({"color_pref": "чорний"})


def test_size_typos_understood_without_patches():
    """Клієнт описується — бот сам зводить до канону, без окремих if на кожну описку."""
    from app.inventory import extract_size, extract_size_preference, normalize_size

    cases = {
        "2xxl": "2XL",
        "2XXL": "2XL",
        "2ххл": "2XL",
        "2 ХХЛ": "2XL",
        "2-хл": "2XL",
        "2 хл": "2XL",
        "2x": "2XL",
        "2х": "2XL",
        "xxl": "2XL",
        "ХХЛ": "2XL",
        "xxxL": "3XL",
        "3xxl": "3XL",
        "3хххл": "3XL",
        "4 xL": "4XL",
        "4ХЛ": "4XL",
        "ХЛ": "XL",
        "xl": "XL",
        "XXXXL": "4XL",
        "5хл": "5XL",
        "Потрібна 2xxl": "2XL",
        "Тоді давайте 2хл": "2XL",
        "Розмір або XXXL": "3XL",
        "Чорний колір, розмір XXL": "2XL",
        "Мені потрібен 4xl, такий є?": "4XL",
    }
    for raw, want in cases.items():
        assert normalize_size(raw) == want or extract_size(raw) == want, (raw, want)
        got = extract_size(raw) or normalize_size(raw)
        assert got == want, f"{raw!r} → {got!r}, want {want!r}"
        if len(raw) < 40:
            pref = extract_size_preference(raw)
            assert pref == want, f"pref {raw!r} → {pref!r}"
    assert retail.is_size_exchange("костюм,,мне нужен оомен уже")
    assert retail.is_exchange_howto_ask("Сейчас, что я должна сделать??")
