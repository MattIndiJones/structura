"""Probe F2: crash scenario for a 2Y Athena vega-hedged 1:1 with 6M or 24M 90 % puts, delta-hedged at the close."""
import sys
from pathlib import Path
from datetime import date

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.core.hedge_pricing import HedgePricer, PriceCache, Vanilla, issue
from backend.app.core.hedge_study import HedgeStudyRequest

NOMINAL = 1_000_000
req = HedgeStudyRequest.model_validate({
    "tickers": ["TEST.PA"], "launches": ["2024-01-02"], "end_date": "2024-07-15",
    "terms": {"months": 24, "observation_months": 3, "nominal": NOMINAL},
    "market": {"rate": .03, "dividend": .02, "volatility": .22},
    "paths": 8192, "grid": 52,
})
pricer = HedgePricer(req, PriceCache())
strike = date(2024, 1, 2)
iss = issue(req, "TEST.PA", strike, 100., "XPAR")
hist = ([strike.isoformat()], [100.])
base = pricer.exotic(iss, "TEST.PA", strike, 100., *hist, {"delta", "vega"})
desk_delta = -base["delta"] * NOMINAL
desk_vega = -base["vega"] * NOMINAL


def product_pnl(spot, vol_shift):
    shocked = pricer.exotic(iss, "TEST.PA", strike, spot, *hist, (), pricing_spot=spot, volatility_shift=vol_shift)
    return -(shocked["price"] - base["price"]) * NOMINAL


puts = {}
for months, expiry in ((6, date(2024, 7, 2)), (24, date(2026, 1, 2))):
    contract = Vanilla(expiry, round(pricer.forward(100., (expiry - strike).days / 365.25) * .9, 4), "put")
    risk = pricer.vanilla(contract, "TEST.PA", strike, 100., {"delta", "vega"})
    puts[months] = (contract, risk, round(-desk_vega / risk["vega"]))

print(f"Athena 2Y · desk delta {desk_delta:,.0f} titres · vega {desk_vega:,.0f} €/pt")
for move in (-.10, -.20):
    spot = 100. * (1 + move)
    print(f"\nSpot {move:+.0%} en une séance, hedge delta du book à la clôture précédente")
    for label, product_shift, put_shift in (("vol parallèle +10 pts", .10, .10),
                                            ("vol en racine du temps : 2Y +7 pts, 6M +14 pts", .07, .14)):
        prod = product_pnl(spot, product_shift) + desk_delta * 0  # desk delta is hedged below
        line = [f"  {label}: produit seul (delta-couvert) {prod + (-desk_delta) * (spot - 100.):,.0f} €"]
        for months, (contract, risk, qty) in puts.items():
            shift = put_shift if months == 6 else product_shift
            shocked = pricer.vanilla(contract, "TEST.PA", strike, spot, volatility_shift=shift)["price"]
            option = qty * (shocked - risk["price"])
            shares = -(desk_delta + qty * risk["delta"])
            total = prod + option + shares * (spot - 100.)
            line.append(f"+ puts {months}M ({qty:,}) {total:,.0f} €")
        print(" · ".join(line))
