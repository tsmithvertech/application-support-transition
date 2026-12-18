import datetime as dt
from decimal import Decimal as D

from app.offer_math import OfferInputs, OfferSettings, Tier, Val, compute_offer, offer_payload

TODAY = dt.date(2026, 12, 18)
BOOK = [Tier("Essential", D("12000"), D("0"), D("20000"), "scope A", "SLA A"),
        Tier("Plus", D("30000"), D("20000"), None, "scope B", "SLA B")]


def full_inputs(**over):
    base = dict(
        remaining_balance=Val(D("6000"), True, "po"),
        balance_as_of=Val(dt.date(2026, 12, 1), True, "po"),
        current_rate=Val(D("150"), True, "agreement"),
        t12_billed=Val(D("24000"), True, "netsuite"),
        t12_hours=Val(D("160"), True, "netsuite"),
        renewal_date=Val(dt.date(2027, 3, 1), True, "agreement"),
    )
    base.update(over)
    return OfferInputs(**base)


def settings(**over):
    s = dict(price_book=BOOK, next_year_rate=D("165"), balance_credit_on=True,
             balance_credit_pct=D("50"), incentive_on=True, incentive_amount=D("1000"))
    s.update(over)
    return OfferSettings(**s)


def outs(inputs, s):
    rep = compute_offer(inputs, s, TODAY)
    assert len(rep.scenarios) == 1
    return rep.scenarios[0]["outputs"]


def test_full_inputs_compute_every_output():
    o = outs(full_inputs(), settings())
    assert o["monthly_run_rate"].value == D("2000.00")
    assert o["po_runway_months"].value == D("3.0")
    assert o["po_exhaustion_date"].value == dt.date(2026, 12, 1) + dt.timedelta(days=91)
    assert o["recommended_tier"].value == "Plus"
    assert o["subscription_vs_tm_annual"].value == D("6000.00")
    assert o["rate_lock_value"].value == D("2400.00")
    assert o["balance_credit"].value == D("3000.00")
    assert o["net_first_year_price"].value == D("26000.00")
    assert all(x.status == "ok" for x in o.values())
    assert not any(x.confirm for x in o.values())


def test_missing_input_is_not_computable_and_named():
    o = outs(full_inputs(t12_billed=Val(None)), settings())
    for name in ("monthly_run_rate", "po_runway_months", "recommended_tier"):
        assert o[name].status == "not_computable"
    assert o["monthly_run_rate"].missing == ["t12_billed"]
    assert "t12_billed" in o["recommended_tier"].missing
    assert o["net_first_year_price"].status == "not_computable"
    assert o["rate_lock_value"].status == "ok"  # does not need billed amount


def test_empty_price_book_means_not_computable():
    o = outs(full_inputs(), settings(price_book=[]))
    assert o["recommended_tier"].missing == ["price_book"]
    assert o["subscription_vs_tm_annual"].status == "not_computable"
    assert o["net_first_year_price"].status == "not_computable"


def test_missing_settings_named():
    o = outs(full_inputs(), settings(next_year_rate=None, balance_credit_pct=None))
    assert o["rate_lock_value"].missing == ["next_year_rate"]
    assert o["balance_credit"].missing == ["balance_credit_pct"]
    assert "balance_credit_pct" in o["net_first_year_price"].missing


def test_policies_off_by_default():
    o = outs(full_inputs(), OfferSettings(price_book=BOOK))
    assert o["balance_credit"].status == "not_applicable"
    assert o["net_first_year_price"].value == D("30000.00")  # no credit, no incentive


def test_unverified_input_marks_confirm():
    o = outs(full_inputs(remaining_balance=Val(D("6000"), False, "import")), settings())
    assert o["po_runway_months"].confirm
    assert o["balance_credit"].confirm
    assert o["net_first_year_price"].confirm
    assert not o["monthly_run_rate"].confirm


def test_stale_balance_flagged_with_as_of_date():
    old = dt.date(2026, 9, 1)
    o = outs(full_inputs(balance_as_of=Val(old, True)), settings())
    assert o["po_exhaustion_date"].stale and o["po_exhaustion_date"].as_of == old
    assert o["po_runway_months"].stale
    assert o["balance_credit"].stale
    fresh = outs(full_inputs(), settings())
    assert not fresh["po_exhaustion_date"].stale


def test_staleness_limit_is_a_setting():
    o = outs(full_inputs(), settings(staleness_days=10))  # as-of is 17 days old
    assert o["po_runway_months"].stale


def test_zero_billed_has_no_runway():
    o = outs(full_inputs(t12_billed=Val(D("0"), True)), settings())
    assert o["po_runway_months"].status == "not_computable"


def test_conflicting_inputs_compute_each_value():
    inp = full_inputs(remaining_balance=Val(D("6000"), True, "po", alternatives=(D("3000"),)))
    rep = compute_offer(inp, settings(), TODAY)
    assert rep.conflicted and len(rep.scenarios) == 2
    runways = sorted(s["outputs"]["po_runway_months"].value for s in rep.scenarios)
    assert runways == [D("1.5"), D("3.0")]
    assert {s["choice"]["remaining_balance"] for s in rep.scenarios} == {D("6000"), D("3000")}


def test_two_conflicts_expand_to_four():
    inp = full_inputs(remaining_balance=Val(D("6000"), True, alternatives=(D("3000"),)),
                      t12_billed=Val(D("24000"), True, alternatives=(D("12000"),)))
    assert len(compute_offer(inp, settings(), TODAY).scenarios) == 4


def test_payload_is_json_safe_and_carries_inputs():
    import json

    payload = offer_payload(compute_offer(full_inputs(), settings(), TODAY))
    text = json.dumps(payload)
    assert "6000.00" in text and "2026-12-01" in text
    run = payload["scenarios"][0]["outputs"]["po_runway_months"]
    assert {i["name"] for i in run["inputs"]} == {"remaining_balance", "t12_billed"}
