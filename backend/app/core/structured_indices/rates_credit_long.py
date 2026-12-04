"""Build the versioned twenty-year Research plans from the shared catalogue."""

from bisect import bisect_left, bisect_right
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from hashlib import sha256
from math import exp
from pathlib import Path
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from ..valuation_context import json_transport_fingerprint


PARIS = ZoneInfo("Europe/Paris")
TENORS = (1, 2, 5, 10)
NOMINAL = 1_000_000.0
SCENARIOS = ("SYNTH.TAUX.NORMAL", "SYNTH.TAUX.BAS", "SYNTH.CREDIT.STRESS")
DEFAULTS = {4: (.35, 0), 9: (.20, 3), 15: (0.0, 0)}


def clock(day, hour):
    return datetime.combine(day, time(hour), PARIS).isoformat()


def source(reference):
    return {"kind": "synthetic", "provider": "QISTRA_SYNTHETIC", "reference": reference}


def payment(schedule, flow_id, day, amount):
    rounded = Decimal(str(amount)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return {"fact_id": flow_id + "-paid", "version": 1, "schedule_fingerprint": schedule.fingerprint,
            "flow_id": flow_id, "effect_date": day.isoformat(), "amount_eur": float(rounded), "status": "validated",
            "source": source(flow_id), "available_at": clock(day, 16), "validated_at": clock(day, 16)}


def read_market(root, code, version):
    from ...services.common_market import read_scenario, read_series

    scenario = read_scenario(root, code, version)
    fields = {}
    days = None
    for series, series_version in scenario["series_versions"].items():
        manifest, values = read_series(root, series, series_version)
        if manifest["metadata"]["kind"] != "synthetic" or manifest["metadata"]["unit"] != "rate_fraction":
            raise ValueError(f"Série incompatible avec le scénario {code}: {series}")
        history = {stamp.date(): float(value) for stamp, value in values.items()}
        grid = tuple(history)
        if days is not None and days != grid:
            raise ValueError(f"Grille TARGET divergente pour {series}")
        days = grid
        fields[manifest["metadata"]["field"]] = history
    if len(days) != 5120 or (days[0].isoformat(), days[-1].isoformat()) != (scenario["start"], scenario["end"]):
        raise ValueError("Le témoin doit couvrir les 5 120 séances du jeu publié.")
    return scenario, days, fields


def credit_event(name, days, issue_day, recovery, delay):
    default_day = days[bisect_left(days, issue_day + timedelta(days=155))]
    due = days[bisect_left(days, default_day + timedelta(days=5))]
    paid = days[bisect_left(days, due) + delay]
    key = f"{name}-default"

    def fact(kind, day, hour, **extra):
        return {"default_id": key, "fact_id": f"{key}-{kind}", "kind": kind, "version": 1,
                "effect_date": day.isoformat(), "available_at": clock(day, hour),
                "validated_at": clock(day, hour), **extra}

    return {"millesime_id": name, "default_id": key, "notice": default_day.isoformat(),
            "due": due.isoformat(), "paid": paid.isoformat(), "next": days[bisect_right(days, paid)].isoformat(),
            "recovery": recovery, "facts": (fact("default", default_day, 10),
            fact("recovery_final", default_day, 15, recovery_fraction=recovery),
            fact("settlement_confirmed", paid, 16, default_version=1, recovery_version=1))}


def vintage_schedule(instrument, number, day, days, fields):
    from ..calendars import add_business_days
    from ..product.credit_pilot import benchmark_terms
    from ..product.native_schedule import resolve_native_schedule
    from ..product.rates_pilot import pilot_terms

    name = f"{instrument.lower()}-{number:02d}"
    if instrument == "FRN":
        template = pilot_terms()[0]
        start = add_business_days(day, 2, "TARGET")
        terms = template.model_copy(update={"effective_date": start, "maturity_date": start + relativedelta(years=2),
                                           "floating_leg": template.floating_leg.model_copy(update={"margin_bps": 300.0})})
    else:
        terms = benchmark_terms("CLN", "JULY-DUE").model_copy(update={
            "effective_date": day, "maturity_date": day + relativedelta(years=1), "reference_entity_id": name,
        })
    schedule = resolve_native_schedule(terms).schedule
    vintage = {"millesime_id": name, "terms_version": 1, "terms": terms.model_dump(mode="json"),
               "intent": {"nominal": NOMINAL, "side": "BUY"}}
    periods = schedule.legs[0].periods
    if instrument == "FRN":
        end = periods[3].payment_date
        fixings, payments = [], []
        for period in periods:
            fixing_day = period.fixing_date
            rate = fields["EURIBOR3M"].get(fixing_day)
            if rate is None:
                if fixing_day <= min(end, days[-1]):
                    raise ValueError(f"Fixing absent au {fixing_day}")
                continue
            key = f"euribor-3m-{fixing_day}"
            fixings.append({"fixing_id": key, "version": 1, "observation_date": fixing_day.isoformat(),
                            "currency": "EUR", "index": "EURIBOR", "tenor": "3M", "rate": rate, "status": "validated",
                            "source": source(key), "available_at": clock(fixing_day, 16),
                            "validated_at": clock(fixing_day, 16)})
            accrued = NOMINAL * (rate + terms.floating_leg.margin_bps / 10_000) * period.year_fraction
            payments.append(payment(schedule, period.flow_id, period.payment_date, accrued))
        return vintage, end, fixings, payments, None

    principal, = schedule.legs[1].events
    end = max(principal.date, periods[-1].payment_date)
    event = None
    if number in DEFAULTS:
        event = credit_event(name, days, day, *DEFAULTS[number])
        end = date.fromisoformat(event["paid"])
    payments = [payment(schedule, period.flow_id, period.payment_date,
                        NOMINAL * terms.fixed_leg.coupon_rate * period.year_fraction) for period in periods]
    payments.append(payment(schedule, principal.flow_id, principal.date, NOMINAL))
    return vintage, end, [], payments, event


def make_market(instrument, code, fields, day, vintage, fixings, payments, event):
    mark = day.isoformat()
    market_id = f"{vintage['millesime_id']}-{mark}"
    published = clock(day, 16)
    market = {"market_id": market_id, "market_version": 1, "market_date": mark}
    if instrument == "FRN":
        for role, prefix, index, tenor in (("discount", "OIS", "ESTR", None),
                                            ("projection", "PROJECTION", "EURIBOR", "3M")):
            pillars = [{"date": mark, "factor": 1.0}]
            for years in TENORS:
                node = day + relativedelta(years=years)
                rate = fields[f"{prefix}.{years}Y"][day]
                pillars.append({"date": node.isoformat(), "factor": exp(-rate * (node - day).days / 365)})
            market[role] = {"curve_id": f"{market_id}-{role}", "version": 1, "role": role, "currency": "EUR",
                            "index": index, "tenor": tenor, "anchor_date": mark, "pillars": pillars,
                            "source": source(f"{code}:{prefix}:{mark}"), "available_at": published,
                            "validated_at": published}
        market.update(kind="rates", frn_funding_bps=0.0,
                      fixings=[fact for fact in fixings if fact["observation_date"] <= mark])
    else:
        market.update(kind="cln_research", source=source(f"{code}:{mark}"), available_at=published,
                      validated_at=published, reference_entity_id=vintage["terms"]["reference_entity_id"],
                      ois_rate=fields["OIS.1Y"][day], hazard_rate=fields["HAZARD"][day],
                      funding_bps=fields["FUNDING"][day] * 10_000, pricing_recovery_fraction=fields["RECOVERY"][day])
        if event and mark >= event["notice"]:
            market.update(default_id=event["default_id"], settlement_date=event["due"],
                          credit_facts=[fact for fact in event["facts"] if fact["effect_date"] <= mark])
            payments = [fact for fact in payments if fact["effect_date"] < event["notice"]]
    market["payments"] = [fact for fact in payments if fact["effect_date"] <= mark]
    return market


@lru_cache(maxsize=3)
def make_plan(root, code, version):
    scenario, days, fields = read_market(root, code, version)
    instrument = "CLN" if code == SCENARIOS[-1] else "FRN"
    sessions = {day: {"day": day.isoformat(), "cutoff": clock(day, 17), "jobs": [], "roll": None} for day in days}
    vintages, events = [], []
    start_index = 0
    while start_index < len(days):
        day = days[start_index]
        vintage, end, fixings, payments, event = vintage_schedule(instrument, len(vintages) + 1, day, days, fields)
        vintages.append(vintage)
        if event:
            events.append(event)
            for key in ("due", "paid"):
                sessions[date.fromisoformat(event[key])]["roll"] = {
                    "replacement_millesime_id": f"cln-{len(vintages) + 1:02d}", "sell_held": False}
        end_index = bisect_right(days, end)
        name = vintage["millesime_id"]
        for index in range(start_index, end_index):
            operation = "issue" if index == start_index else "mtm"
            session = sessions[days[index]]
            session["jobs"].append({"operation": operation, "job_id": f"{name}-{operation}-{days[index]}",
                                    "millesime_id": name, "market": make_market(
                                        instrument, code, fields, days[index], vintage, fixings, payments, event)})
            if operation == "issue" and start_index:
                session["roll"] = {"replacement_millesime_id": name, "sell_held": instrument == "FRN"}
        start_index = end_index - 1 if instrument == "FRN" and end_index < len(days) else end_index
    plan = {"instrument_type": instrument, "coverage": "daily", "initial_nominal_eur": NOMINAL,
            "initial_cash_reserve_eur": 0.0, "sessions": list(sessions.values()), "millesimes": vintages}
    replay_source = Path(__file__).with_name("rates_credit_roll.py").read_bytes().replace(b"\r\n", b"\n")
    digest = json_transport_fingerprint({"plan": plan, "scenario_version": version,
                                         "replay_policy": sha256(replay_source).hexdigest()})
    return scenario, plan, events, digest
