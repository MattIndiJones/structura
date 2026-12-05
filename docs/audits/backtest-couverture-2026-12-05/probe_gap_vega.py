"""Probe D: delta used by a gapped rule around the recall barrier.
Probe F: gamma added by a 1:1 vega hedge with 6M 90 % puts on a 2Y Athena.
"""
import sys
from pathlib import Path
from datetime import date

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.core.hedge_backtest import active_barrier_gaps
from backend.app.core.hedge_pricing import HedgePricer, PriceCache, Vanilla, issue
from backend.app.core.hedge_study import HedgeStudyRequest
from backend.app.services.calibration_sessions import calibration_session_days

NOMINAL = 1_000_000

# ---------------- Probe D ----------------
req = HedgeStudyRequest.model_validate({
    "tickers": ["TEST.PA"], "launches": ["2024-01-02"], "end_date": "2024-07-15",
    "terms": {"months": 6, "observation_months": 3, "nominal": NOMINAL},
    "market": {"rate": .03, "dividend": .02, "volatility": .22},
    "rules": [{"name": "Gap", "barrier_gaps": [{"barrier": "recall", "amount": .02, "window_sessions": 5}]}],
    "paths": 16384, "grid": 52,
})
pricer = HedgePricer(req, PriceCache())
strike = date(2024, 1, 2)
iss = issue(req, "TEST.PA", strike, 100., "XPAR")
asof = date(2024, 3, 27)        # three XPAR sessions before the 02/04 recall observation
days = [d.date().isoformat() for d, _ in calibration_session_days("XPAR", strike, asof)]
rule = req.rules[0]
print("Probe D · Athena 6M, rappel 100 %, gap 2 pts (98 %), 3 séances avant la constatation du", iss.observations[0])
print(f"{'spot':>6} {'delta contractuel':>18} {'delta gappé':>12} {'delta retenu':>13}")
for s in (96., 97.5, 98.5, 99.5, 99.9, 100.1, 100.5, 102.):
    spots = [100.] * (len(days) - 1) + [s]
    contractual = pricer.exotic(iss, "TEST.PA", asof, s, days, spots, {"delta"})
    gaps = active_barrier_gaps(iss, rule, asof, s, "XPAR")
    overrides = tuple((p, rank, shifted) for rank, p, _, _, shifted, _ in gaps)
    gapped = pricer.exotic(iss, "TEST.PA", asof, s, days, spots, {"delta"},
                           gap_levels=overrides or (("M_AC_BAR", 0, .98),))
    c, g = -contractual["delta"] * NOMINAL, -gapped["delta"] * NOMINAL
    used = g if gaps else c
    print(f"{s:>6.1f} {c:>18,.0f} {g:>12,.0f} {used:>13,.0f}   {'gap actif' if gaps else ''}")

# ---------------- Probe F ----------------
req2 = HedgeStudyRequest.model_validate({
    "tickers": ["TEST.PA"], "launches": ["2024-01-02"], "end_date": "2024-07-15",
    "terms": {"months": 24, "observation_months": 3, "nominal": NOMINAL},
    "market": {"rate": .03, "dividend": .02, "volatility": .22},
    "paths": 8192, "grid": 52,
})
pricer2 = HedgePricer(req2, PriceCache())
iss2 = issue(req2, "TEST.PA", strike, 100., "XPAR")
mark = pricer2.exotic(iss2, "TEST.PA", strike, 100., [strike.isoformat()], [100.], {"delta", "vega", "gamma"})
desk_vega = -mark["vega"] * NOMINAL
desk_gamma_1pct = -mark["gamma"] * NOMINAL * .5 * 1.0**2      # EUR for a 1 % move (spot 100)
desk_delta = -mark["delta"] * NOMINAL
print("\nProbe F · Athena 2Y trimestriel, 22 % plat, au strike")
print(f"desk : delta {desk_delta:,.0f} titres · vega {desk_vega:,.0f} €/pt · gamma(1 %) {desk_gamma_1pct:,.0f} €")
for months in (6, 12, 24):
    expiry = date(2024, 7, 2) if months == 6 else date(2025, 1, 2) if months == 12 else date(2026, 1, 2)
    put = Vanilla(expiry, round(pricer2.forward(100., (expiry - strike).days / 365.25) * .9, 4), "put")
    risk = pricer2.vanilla(put, "TEST.PA", strike, 100., {"delta", "vega", "gamma"})
    qty = round(-desk_vega / risk["vega"])
    opt_gamma = qty * risk["gamma"] * .5
    print(f"put {months:>2}M 90 % fwd : vega/u {risk['vega']:.4f} → quantité {qty:,} · prime brute {abs(qty) * risk['price']:,.0f} € "
          f"· gamma(1 %) options {opt_gamma:,.0f} € · gamma net {desk_gamma_1pct + opt_gamma:,.0f} €")
