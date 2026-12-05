"""Probe A/B/C/H: initial-hedge lag, post-recall unwind lag, dividend leak, funding invariance, MC count.

Synthetic XPAR tape, Athena 6M quarterly, 1 M EUR nominal. Read-only use of the real engine.
"""
import sys
from pathlib import Path
from datetime import date

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.core.hedge_pricing import PriceCache
from backend.app.core.hedge_study import HedgeStudyRequest
from backend.app.services.calibration_sessions import calibration_session_days
from backend.app.services.hedge_studies import run_study

sessions = [d.date().isoformat() for d, _ in calibration_session_days("XPAR", date(2024, 1, 2), date(2024, 7, 15))]
spots = []
for day in sessions:
    if day == "2024-01-02":
        s = 100.
    elif day < "2024-02-15":
        s = 105.          # +5 % the session after the strike
    elif day < "2024-04-03":
        s = 102.          # ex-dividend drop of 3.00 on 15/02 (unadjusted close)
    else:
        s = 97.           # -4.9 % the session after the recall fixing
    spots.append(s)
TAPE = {"TEST.PA": {"days": sessions, "spots": spots, "venue": "XPAR", "spot_sessions": sessions}}


def request(**changes):
    base = {
        "tickers": ["TEST.PA"], "launches": ["2024-01-02"], "end_date": "2024-07-15",
        "terms": {"months": 6, "observation_months": 3, "nominal": 1_000_000},
        "market": {"rate": .03, "dividend": .02},
        "rules": [{"name": "Produit seul", "delta_days": 0}, {"name": "Delta quotidien"}],
        "paths": 1024, "grid": 52,
    }
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = {**base[key], **value}
        else:
            base[key] = value
    return HedgeStudyRequest.model_validate(base)


def summary(label, result, cache):
    case = result["cases"][0]
    print(f"\n=== {label} · closed={case['closed']} end={case['end']} · MC computed={cache.misses} reused={cache.hits}")
    print("issue", {k: case["issue"][k] for k in ("desk_price", "client_price", "margin", "strike_date")})
    print("lifecycle", [(f["date"], f["payment_date"], round(f["cf"], 6)) for f in case["lifecycle"]])
    for s in case["strategies"]:
        b = s["bridge"]
        print(f"  {s['name']:<16} pnl={s['pnl']:>12,.0f}  bridge=" + ", ".join(f"{k}={v:,.0f}" for k, v in b.items()))
        spot_orders = [o for r in s["rows"] for o in r["orders"] if o["kind"] == "spot"]
        for o in spot_orders[:2] + spot_orders[-2:]:
            print(f"     order signal={o['signal']} exec={o['date']} qty={o['quantity']:,.0f} mid={o['mid']}")
        held = [(r["date"], round(r["shares"]), r["active"]) for r in s["rows"] if "2024-03-28" <= r["date"] <= "2024-04-04"]
        if s["name"] != "Produit seul":
            print("     shares around recall", held)
            day1 = next(r for r in s["rows"] if r["date"] == "2024-01-03")
            print(f"     P&L of 03/01 (unhedged first session) = {day1['change']:,.0f}")
            day_after = next(r for r in s["rows"] if r["date"] == "2024-04-03")
            print(f"     P&L of 03/04 (session after recall)   = {day_after['change']:,.0f}")


if __name__ == "__main__":
    cache = PriceCache()
    r1 = request()
    res1 = run_study(r1, TAPE, cache)
    summary("A · référence (dividendes manuels vides, comme le défaut Vue)", res1, cache)

    cache_b = PriceCache()
    cache_b.values = dict(cache.values)
    r2 = request(cash_dividends=[{"ticker": "TEST.PA", "ex_date": "2024-02-15", "payment_date": "2024-02-19", "amount": 3.0}])
    res2 = run_study(r2, TAPE, cache_b)
    summary("B · même chemin, détachement de 3,00 importé", res2, cache_b)

    cache_c = PriceCache()
    r3 = request(market={"issuer_spread": .01})
    res3 = run_study(r3, TAPE, cache_c)
    summary("C · spread émetteur 100 pb", res3, cache_c)
