"""Probe A'/B'/C': the probe A/B/C path replayed under the desk conventions (lot « Conventions de desk »).

Same synthetic XPAR tape as probe_hedge_lags.py: Athena 6M quarterly, 1 M EUR nominal,
+5 % the session after the strike, a 3.00 detachment on 15/02, recall on 02/04, -4.9 % the session after.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from probe_hedge_lags import TAPE, request  # noqa: E402  (reuses the tape and the request builder)

from backend.app.core.hedge_pricing import PriceCache  # noqa: E402
from backend.app.services.hedge_studies import run_study  # noqa: E402


def hedged(result, label):
    case = result["cases"][0]
    alone, delta = case["strategies"]
    rows = {row["date"]: row for row in delta["rows"]}
    print(f"\n=== {label}")
    print(f"  marge {case['issue']['margin']:>10,.0f} · q au strike {case['issue']['carry']['dividend_yield']:.4f}"
          f" ({case['issue']['carry']['dividend_source']})")
    print(f"  Produit seul    P&L {alone['pnl']:>10,.0f} · funding {alone['funding']:>8,.0f} dont FTP {alone['funding_ftp']:>7,.0f}")
    print(f"  Delta quotidien P&L {delta['pnl']:>10,.0f} · spot {delta['bridge']['spot']:>8,.0f} · coûts {delta['cost']:>5,.0f}"
          f" · funding {delta['funding']:>7,.0f}")
    print(f"     titres au 02/01 {rows['2024-01-02']['shares']:>6,.0f} · P&L du 03/01 {rows['2024-01-03']['change']:>8,.0f}")
    print(f"     titres au 02/04 {rows['2024-04-02']['shares']:>6,.0f} · P&L du 03/04 {rows['2024-04-03']['change']:>8,.0f}")
    return delta["pnl"]


cache = PriceCache()
base = hedged(run_study(request(), TAPE, cache), "A  · référence (exécution à J+1, défaut archivé)")
fixed = hedged(run_study(request(fixing_execution=True), TAPE, cache), "A' · exécution au fixing (strike et rappel)")
print(f"\n  écart A' − A sur le delta quotidien : {fixed - base:,.0f} €")

detachment = {"ticker": "TEST.PA", "ex_date": "2024-02-15", "amount": 3.0}
dividends = {"TEST.PA": {**TAPE["TEST.PA"], "cash_dividends_yahoo": {
    "provider": "YAHOO_FINANCE", "start": "2022-12-28", "end": "2024-07-15",
    "rows": [{"ticker": "TEST.PA", "ex_date": "2023-02-15", "amount": 3.0}, detachment]}}}
hedged(run_study(request(fixing_execution=True, cash_dividend_source="yahoo"), dividends, cache),
       "B' · détachement encaissé, q saisi à 2 %")
hedged(run_study(request(fixing_execution=True, cash_dividend_source="yahoo", dividend_yield_source="trailing"),
                 dividends, cache), "B''· détachement encaissé, q glissant 12 mois")

for convention in ("ois", "ftp"):
    for spread in (0., .01):
        hedged(run_study(request(fixing_execution=True, funding_convention=convention, market={"issuer_spread": spread}),
                         TAPE, cache), f"C' · spread émetteur {spread:.0%} · funding {convention.upper()}")
