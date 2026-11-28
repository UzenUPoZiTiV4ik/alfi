from app import offers


def make_profile(products=None, countries=None, group_size=1):
    return {
        "uid": "C1",
        "title": "ООО Тест",
        "products": products or [],
        "countries": countries or [],
        "features": [{"id": "feat:fts", "value": ", ".join(countries) if countries else "нет"}],
        "group": {"n": group_size, "revenue": 1e9},
        "suppliers": {"top": [{"uid": "S1", "sector_label": "Металлургия", "share": 0.42}]},
        "customers": {"top": [{"uid": "B1", "sector_label": "Ритейл", "share": 0.61}]},
    }


def make_insight(actions):
    return {
        "headline": "Юань подорожал на 5%",
        "news": {"id": "n1", "title": "Курс юаня"},
        "impact": {"estimate": "≈ −30 млн ₽ к себестоимости"},
        "deadline": {"date": "2026-12-15"},
        "actions": actions,
    }


def test_forward_only_for_ved_company():
    action_text = "Зафиксировать курс юаня форвардом на 3 месяца"
    ved = offers.rank(action_text, make_profile(countries=["Китай"]))
    no_ved = offers.rank(action_text, make_profile())
    assert ved[0][0] == "fx_forward"
    assert all(offer_id != "fx_forward" for offer_id, _ in no_ved)


def test_rate_hedge_needs_loans():
    text = "Оценить рост процентных расходов из-за ключевой ставки"
    with_loans = offers.rank(text, make_profile(products=["Кредиты"]))
    without_loans = offers.rank(text, make_profile())
    assert with_loans[0][0] == "rate_hedge"
    assert all(offer_id != "rate_hedge" for offer_id, _ in without_loans)


def test_word_start_matching():
    # «суд» внутри «государство» и «иск» внутри «риск» не считаются
    ranked = offers.rank("Государство снижает риск для отрасли", make_profile())
    assert all(offer_id != "counterparty_check" for offer_id, _ in ranked)


def test_enrich_insight_prefills_and_dedupes():
    res = make_insight([
        {"title": "Зафиксировать курс юаня", "text": "Купить форвард на платежи поставщику"},
        {"title": "Захеджировать валютный риск", "text": "Форвард на остаток закупок"},
        {"title": "Проверить поставщика", "text": "Запросить отчёт по контрагенту S1"},
    ])
    offers.enrich_insight(res, make_profile(countries=["Китай"]))
    first, second, third = (a.get("offer") for a in res["actions"])
    assert first["id"] == "fx_forward"
    assert second is None or second["id"] != "fx_forward"
    assert third["id"] == "counterparty_check"
    labels = {f["label"]: f["value"] for f in first["fields"]}
    assert labels["Компания"] == "ООО Тест"
    assert labels["Дата исполнения"] == "2026-12-15"
    assert labels["Оценка влияния из разбора"].startswith("≈")
    assert first["demo"] is True


def test_manager_fallback_when_no_product_matches():
    res = make_insight([{"title": "Пересчитать бюджет", "text": "Обновить план на квартал"}])
    offers.enrich_insight(res, make_profile())
    assert res["actions"][0]["offer"]["id"] == "manager"


def test_chat_offers_need_two_hits():
    profile = make_profile(products=["Кредиты"])
    assert offers.for_chat("Ставка выросла.", "что со ставкой?", profile) == []
    found = offers.for_chat("- Рефинансировать кредит по льготной программе", "где взять оборотные деньги", profile)
    assert found and found[0]["id"] == "credit"


def test_saved_chat_offers_get_current_labels():
    old = [{"id": "counterparty_check", "button": "старая подпись", "fields": [{"label": "Контрагент", "value": "S1"}]}]
    fresh = offers.refresh_saved(old)[0]
    assert fresh["button"] == offers.CATALOG["counterparty_check"]["button"]
    assert fresh["icon"] == "sanctions"
    assert fresh["fields"] == old[0]["fields"]
