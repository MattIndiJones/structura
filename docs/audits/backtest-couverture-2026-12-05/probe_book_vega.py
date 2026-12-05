"""Probe M1 bis: where the option costs of the netted book come from, against isolated issuances.

Same ladder and tape as probe_book.py, only the "Delta + vega" rule. The per-issuance journals are
kept for every issuance (the study strips them beyond the first when it has more than four), so the
option premium traded can be summed on both sides. Argument: the vega review cadence in sessions
(5 as in probe_book.py, 1 for a daily review where the review calendar no longer matters).
"""
import sys
from collections import Counter
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[3]))

from backend.app.core.hedge_pricing import PriceCache  # noqa: E402
from backend.app.services import hedge_studies  # noqa: E402
from backend.app.services.hedge_studies import run_study  # noqa: E402

vega_days = int(sys.argv[1]) if len(sys.argv) > 1 else 5
setup = {"__file__": str(HERE.with_name("probe_book.py"))}
exec(HERE.with_name("probe_book.py").read_text(encoding="utf-8").split("cache = PriceCache()")[0], setup)
base = next(rule for rule in setup["request"].rules if rule.name == "Delta + vega")
request = setup["request"].model_copy(update={"rules": [base.model_copy(update={"vega_days": vega_days})]})

replay = hedge_studies.replay_issuance


def detailed(*args, **kwargs):
    kwargs["detail"] = True
    return replay(*args, **kwargs)


hedge_studies.replay_issuance = detailed
result = run_study(request, setup["TAPE"], PriceCache())


def options(rows):
    orders = [order for row in rows for order in row["orders"] if order["kind"] == "option"]
    tenors = [(date.fromisoformat(order["option"]["expiry"]) - date.fromisoformat(order["date"])).days
              for order in orders]
    return {"orders": len(orders), "contracts": sum(abs(order["quantity"]) for order in orders),
            "premium": sum(abs(order["quantity"]) * order["option"]["multiplier"] * order["mid"] for order in orders),
            "option_fees": sum(order["cost"] for order in orders),
            "spot_fees": sum(order["cost"] for row in rows for order in row["orders"] if order["kind"] == "spot"),
            "mean_tenor_days": sum(tenors) / len(tenors) if tenors else None}


book = result["book"]["strategies"][0]
print(f"Revue vega toutes les {vega_days} séance(s)")
print(f"Book     P&L {book['pnl']:>10,.0f}  frais {book['cost']:>7,.0f}  plafonnés {book['capped_orders']}  ", options(book["rows"]))
isolated = Counter()
for case in result["cases"]:
    strategy = case["strategies"][0]
    measured = options(strategy["rows"])
    print(f"Émission {case['issue']['strike_date']}  P&L {strategy['pnl']:>10,.0f}  frais {strategy['cost']:>7,.0f}  ", measured)
    for key in ("orders", "contracts", "premium", "option_fees", "spot_fees"):
        isolated[key] += measured[key]
print(f"Isolées  P&L {book['isolated']['pnl']:>10,.0f}  frais {book['isolated']['cost']:>7,.0f}  ", dict(isolated))
print("Position options du book toutes les 20 séances :",
      [(row["date"], row["options"].get("TEST.PA", 0)) for row in book["rows"][::20]])
