"""Offer math (spec section 6).

Pure functions: no database, no network, no clock (callers pass `today`).
A missing input yields `not computable` and names the field; nothing is ever defaulted or estimated.
Every output records the inputs it used and whether each was verified.
"""
from __future__ import annotations

import datetime as dt
import itertools
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

CENT = Decimal("0.01")
DAYS_PER_MONTH = Decimal("30.4375")
MAX_SCENARIOS = 16


def _q(d: Decimal) -> Decimal:
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def _dec(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    return v if isinstance(v, Decimal) else Decimal(str(v))


@dataclass(frozen=True)
class Val:
    """One input. `alternatives` holds extra values when sources conflict."""

    value: Any = None
    verified: bool = False
    source: str = ""
    alternatives: tuple = ()

    @property
    def conflicted(self) -> bool:
        return len(self.alternatives) > 0

    def choices(self) -> list[Any]:
        return [self.value, *self.alternatives] if self.conflicted else [self.value]


@dataclass(frozen=True)
class Tier:
    name: str
    annual_price: Decimal
    min_spend: Decimal = Decimal(0)
    max_spend: Decimal | None = None  # exclusive upper bound; None = no upper bound
    scope: str = ""
    sla: str = ""


@dataclass
class OfferInputs:
    remaining_balance: Val = field(default_factory=Val)
    balance_as_of: Val = field(default_factory=Val)
    current_rate: Val = field(default_factory=Val)
    t12_billed: Val = field(default_factory=Val)
    t12_hours: Val = field(default_factory=Val)
    renewal_date: Val = field(default_factory=Val)


@dataclass
class OfferSettings:
    price_book: list[Tier] = field(default_factory=list)
    next_year_rate: Decimal | None = None
    balance_credit_on: bool = False
    balance_credit_pct: Decimal | None = None  # percent, e.g. 50 means 50%
    incentive_on: bool = False
    incentive_amount: Decimal | None = None
    staleness_days: int = 60


@dataclass
class InputUse:
    name: str
    value: Any
    verified: bool
    source: str = ""


@dataclass
class Output:
    name: str
    status: str  # ok | not_computable | not_applicable
    value: Any = None
    missing: list[str] = field(default_factory=list)
    inputs: list[InputUse] = field(default_factory=list)
    confirm: bool = False  # built on at least one unverified input
    stale: bool = False
    as_of: dt.date | None = None
    note: str = ""


def _used(name: str, v: Val, value: Any) -> InputUse:
    return InputUse(name, value, v.verified, v.source)


def _missing(name: str, *names: str) -> Output:
    return Output(name, "not_computable", missing=list(names))


def _finish(o: Output) -> Output:
    o.confirm = any(not i.verified for i in o.inputs)
    return o


def _compute_one(inp: dict[str, tuple[Val, Any]], s: OfferSettings, today: dt.date) -> dict[str, Output]:
    """Compute outputs for one concrete choice of every input. `inp[name] = (Val, chosen value)`."""

    def get(name):
        v, chosen = inp[name]
        return v, (None if chosen is None else chosen)

    out: dict[str, Output] = {}

    billed_v, billed = get("t12_billed")
    hours_v, hours = get("t12_hours")
    bal_v, bal = get("remaining_balance")
    asof_v, asof = get("balance_as_of")
    rate_v, rate = get("current_rate")

    billed, hours, bal, rate = _dec(billed), _dec(hours), _dec(bal), _dec(rate)

    # Monthly T&M run-rate
    if billed is None:
        out["monthly_run_rate"] = _missing("monthly_run_rate", "t12_billed")
    else:
        o = Output("monthly_run_rate", "ok", _q(billed / 12), inputs=[_used("t12_billed", billed_v, billed)])
        out["monthly_run_rate"] = _finish(o)

    # Months of PO runway
    miss = [n for n, x in (("remaining_balance", bal), ("t12_billed", billed)) if x is None]
    if miss:
        out["po_runway_months"] = _missing("po_runway_months", *miss)
    elif billed == 0:
        out["po_runway_months"] = Output("po_runway_months", "not_computable",
                                         missing=["t12_billed (zero billed; no run-rate)"])
    else:
        runway = bal / (billed / 12)
        o = Output("po_runway_months", "ok", runway.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP),
                   inputs=[_used("remaining_balance", bal_v, bal), _used("t12_billed", billed_v, billed)])
        out["po_runway_months"] = _finish(o)

    # Balance staleness applies to everything built on the balance.
    stale = asof is not None and (today - asof).days > s.staleness_days

    # Expected PO exhaustion date
    rw = out["po_runway_months"]
    miss = list(rw.missing) if rw.status != "ok" else []
    if asof is None:
        miss.append("balance_as_of")
    if miss:
        out["po_exhaustion_date"] = _missing("po_exhaustion_date", *dict.fromkeys(miss))
    else:
        days = int((Decimal(str(rw.value)) * DAYS_PER_MONTH).to_integral_value(ROUND_HALF_UP))
        o = Output("po_exhaustion_date", "ok", asof + dt.timedelta(days=days),
                   inputs=[*rw.inputs, _used("balance_as_of", asof_v, asof)], stale=stale, as_of=asof)
        out["po_exhaustion_date"] = _finish(o)
    if rw.status == "ok":
        rw.stale, rw.as_of = stale, asof

    # Recommended tier
    tier: Tier | None = None
    if not s.price_book:
        out["recommended_tier"] = _missing("recommended_tier", "price_book")
    elif billed is None:
        out["recommended_tier"] = _missing("recommended_tier", "t12_billed")
    else:
        for t in s.price_book:
            if billed >= t.min_spend and (t.max_spend is None or billed < t.max_spend):
                tier = t
                break
        if tier is None:
            out["recommended_tier"] = Output("recommended_tier", "not_computable",
                                             missing=["price_book band covering t12_billed"],
                                             inputs=[_used("t12_billed", billed_v, billed)])
        else:
            out["recommended_tier"] = _finish(Output(
                "recommended_tier", "ok", tier.name, inputs=[_used("t12_billed", billed_v, billed)],
                note=f"{tier.scope} | {tier.sla}".strip(" |")))

    # Subscription vs T&M, annual
    if tier is None:
        out["subscription_vs_tm_annual"] = _missing("subscription_vs_tm_annual",
                                                    *(out["recommended_tier"].missing or ["recommended_tier"]))
    else:
        o = Output("subscription_vs_tm_annual", "ok", _q(tier.annual_price - billed),
                   inputs=[*out["recommended_tier"].inputs, InputUse("tier_annual_price", tier.annual_price, True, "price book")])
        out["subscription_vs_tm_annual"] = _finish(o)

    # Rate-lock value
    miss = [n for n, x in (("next_year_rate", s.next_year_rate), ("current_rate", rate), ("t12_hours", hours)) if x is None]
    if miss:
        out["rate_lock_value"] = _missing("rate_lock_value", *miss)
    else:
        o = Output("rate_lock_value", "ok", _q((s.next_year_rate - rate) * hours),
                   inputs=[_used("current_rate", rate_v, rate), _used("t12_hours", hours_v, hours),
                           InputUse("next_year_rate", s.next_year_rate, True, "settings")])
        out["rate_lock_value"] = _finish(o)

    # Balance credit
    if not s.balance_credit_on:
        out["balance_credit"] = Output("balance_credit", "not_applicable", Decimal("0.00"),
                                       note="balance credit policy is off")
    else:
        miss = [n for n, x in (("balance_credit_pct", s.balance_credit_pct), ("remaining_balance", bal)) if x is None]
        if miss:
            out["balance_credit"] = _missing("balance_credit", *miss)
        else:
            o = Output("balance_credit", "ok", _q(bal * s.balance_credit_pct / 100),
                       inputs=[_used("remaining_balance", bal_v, bal),
                               InputUse("balance_credit_pct", s.balance_credit_pct, True, "settings")],
                       stale=stale, as_of=asof)
            out["balance_credit"] = _finish(o)

    # Incentive is an input to net price, not a reported output of its own.
    incentive: Decimal | None = Decimal(0)
    inc_miss: list[str] = []
    if s.incentive_on:
        if s.incentive_amount is None:
            inc_miss, incentive = ["incentive_amount"], None
        else:
            incentive = s.incentive_amount

    # Net first-year price
    miss = list(out["recommended_tier"].missing) if tier is None else []
    miss += out["balance_credit"].missing if out["balance_credit"].status == "not_computable" else []
    miss += inc_miss
    if miss:
        out["net_first_year_price"] = _missing("net_first_year_price", *dict.fromkeys(miss))
    else:
        credit = Decimal(str(out["balance_credit"].value))
        o = Output("net_first_year_price", "ok", _q(tier.annual_price - credit - incentive),
                   inputs=[InputUse("tier_annual_price", tier.annual_price, True, "price book"),
                           *out["balance_credit"].inputs, *out["recommended_tier"].inputs],
                   stale=out["balance_credit"].stale, as_of=out["balance_credit"].as_of)
        out["net_first_year_price"] = _finish(o)
    return out


@dataclass
class OfferReport:
    conflicted: bool
    scenarios: list[dict]  # each: {"choice": {input: value}, "outputs": {name: Output}}


def compute_offer(inputs: OfferInputs, settings: OfferSettings, today: dt.date) -> OfferReport:
    """Compute every output. Where sources conflict on an input, compute once per value."""
    names = ["remaining_balance", "balance_as_of", "current_rate", "t12_billed", "t12_hours", "renewal_date"]
    vals = {n: getattr(inputs, n) for n in names}
    conflicted_names = [n for n in names if vals[n].conflicted]
    combos = list(itertools.product(*[vals[n].choices() for n in conflicted_names])) or [()]
    if len(combos) > MAX_SCENARIOS:
        raise ValueError("too many conflicting inputs to expand")
    scenarios = []
    for combo in combos:
        chosen = {n: v.value for n, v in vals.items()}
        chosen.update(dict(zip(conflicted_names, combo)))
        outputs = _compute_one({n: (vals[n], chosen[n]) for n in names}, settings, today)
        scenarios.append({"choice": {n: chosen[n] for n in conflicted_names}, "outputs": outputs})
    return OfferReport(conflicted=bool(conflicted_names), scenarios=scenarios)


def _json(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


def offer_payload(report: OfferReport) -> dict:
    """JSON-safe form stored as the plan's `offer` and sent to the model as the only source of figures."""
    def out_json(o: Output) -> dict:
        return {
            "status": o.status, "value": _json(o.value), "missing": o.missing,
            "confirm": o.confirm, "stale": o.stale, "as_of": _json(o.as_of), "note": o.note,
            "inputs": [{"name": i.name, "value": _json(i.value), "verified": i.verified, "source": i.source}
                       for i in o.inputs],
        }

    return {
        "conflicted": report.conflicted,
        "scenarios": [{"choice": {k: _json(v) for k, v in s["choice"].items()},
                       "outputs": {k: out_json(o) for k, o in s["outputs"].items()}}
                      for s in report.scenarios],
    }
