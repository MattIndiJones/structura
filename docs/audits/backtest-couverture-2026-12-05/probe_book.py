"""Probe M1: a monthly ladder of issuances replayed one by one, then as one netted book.

Synthetic XPAR-like weekday tape: a slow rally, a 25 % fall over three weeks in May 2024, then a
partial recovery. Six Athena 6M quarterly issues of 1 M EUR, launched on the first session of each
month from January to June 2024. Flat rate and dividend, desk conventions for execution and funding.
"""
import sys
from datetime import date, timedelta
from math import exp
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.core.hedge_pricing import PriceCache  # noqa: E402
from backend.app.core.hedge_study import HedgeStudyRequest  # noqa: E402
from backend.app.services.hedge_studies import run_study  # noqa: E402

HOLIDAYS = {(1, 1), (3, 29), (4, 1), (5, 1), (12, 25), (12, 26)}
days, spots = [], []
day, level = date(2024, 1, 2), 100.
while day <= date(2025, 1, 31):
    if day.weekday() < 5 and (day.month, day.day) not in HOLIDAYS:
        if date(2024, 5, 6) <= day <= date(2024, 5, 24):
            level *= exp(-.0192)          # about -25 % over fifteen sessions
        elif day > date(2024, 5, 24):
            level *= exp(.0009)           # slow recovery
        else:
            level *= exp(.0004)           # slow rally
        days.append(day.isoformat())
        spots.append(round(level, 4))
    day += timedelta(days=1)
TAPE = {"TEST.PA": {"days": days, "spots": spots, "venue": "XPAR"}}
LAUNCHES = ["2024-01-02", "2024-02-01", "2024-03-01", "2024-04-02", "2024-05-02", "2024-06-03"]

request = HedgeStudyRequest.model_validate({
    "tickers": ["TEST.PA"], "launches": LAUNCHES, "end_date": "2025-01-31",
    "terms": {"months": 6, "observation_months": 3, "nominal": 1_000_000, "coupon": .02},
    "market": {"rate": .03, "dividend": .02, "issuer_spread": .01},
    "rules": [{"name": "Produit seul", "delta_days": 0}, {"name": "Delta quotidien"},
              {"name": "Delta hebdomadaire", "delta_days": 5, "delta_band_bp": 5},
              {"name": "Delta + vega", "vega_days": 5, "vega_band_bp": 1, "option_strike_mode": "forward"}],
    "fixing_execution": True, "funding_convention": "ftp", "book": True,
    "paths": 1024, "grid": 52,
})

cache = PriceCache()
result = run_study(request, TAPE, cache)
book = result["book"]
print(f"MC calculés {cache.misses} · repris {cache.hits}")
print("Émissions :", ", ".join(f"{line['strike_date']} → fin {line['end']}" for line in book["issuances"]))
print(f"\n{'Règle':<20}{'P&L book':>11}{'P&L isolés':>12}{'Frais book':>12}{'Frais isolés':>14}"
      f"{'Ordres spot':>13}{'(isolés)':>10}{'Ordres options':>16}{'(isolés)':>10}")
for item in book["strategies"]:
    iso = item["isolated"]
    print(f"{item['name']:<20}{item['pnl']:>11,.0f}{iso['pnl']:>12,.0f}{item['cost']:>12,.0f}{iso['cost']:>14,.0f}"
          f"{item['spot_orders']:>13}{iso['spot_orders']:>10}{item['option_orders']:>16}{iso['option_orders']:>10}")
print(f"\n{'Règle':<20}{'Marge':>10}{'P&L marché':>12}{'Drawdown':>10}{'Pire jour':>11}{'VaR 99 %':>10}"
      f"{'ES 97,5 %':>11}{'n':>5}{'|Δ| max':>10}")
for item in book["strategies"]:
    print(f"{item['name']:<20}{item['margin']:>10,.0f}{item['market_pnl']:>12,.0f}{item['drawdown']:>10,.0f}"
          f"{item['worst_day']:>11,.0f}{item['var99']:>10,.0f}{item['es975']:>11,.0f}{item['observations']:>5}"
          f"{item['max_delta']:>10,.0f}")

print("\nChocs de fin de mois, P&L desk en € (positif = gain) : produit seul / delta quotidien / delta + vega")
for stress in book["stresses"]:
    values = [stress["rules"][name] for name in ("Produit seul", "Delta quotidien", "Delta + vega")]
    print(f"  {stress['date']}" + "".join(
        f"   {label} " + " / ".join(f"{item[key]:,.0f}" for item in values)
        for key, label in (("spot_-30", "spot −30 %"), ("spot_-10", "spot −10 %"), ("vol_+5", "vol +5"),
                           ("vol_-5", "vol −5"))))

rows = {row["date"]: row for row in book["days"]}
for day in ("2024-04-30", "2024-05-31"):
    row = rows[day]
    print(f"\n{day} : {row['live']} émissions vivantes, spot {row['spots']['TEST.PA']:.2f}, "
          f"delta produit {row['delta_product']['TEST.PA']:,.0f} €/1 %, gamma produit {row['gamma_product']:,.0f} €")
    if row["vega_buckets"]:
        print("  vega produit par bucket :", {label: round(value) for label, value
                                              in zip(book["vega_buckets"], row["vega_buckets"]["TEST.PA"])})
    for line in book["issuances"]:
        if line["strike_date"] <= day and (line["end"] is None or line["end"] > day):
            protection = line["levels"]["protection"] * line["spot"]
            print(f"  émission {line['strike_date']} : protection {protection:.2f}, "
                  f"distance {row['spots']['TEST.PA'] / protection - 1:+.1%}")
