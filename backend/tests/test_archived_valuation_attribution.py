from copy import deepcopy
from math import fsum

import pytest

from backend.app.core import archived_valuation_attribution as attribution
from backend.app.core.valuation_context import ValuationContext


def _archive(spots, *, maturity, dividends, vol, rate, seed):
    context = ValuationContext(
        underlyings=[{"ticker": name, "sigma": sigma, "q": q}
                     for name, sigma, q in zip(("A", "B"), vol, dividends)],
        corr_matrix=[[1, 0], [0, 1]], r=rate, T=maturity, N=4, model="constant", seed=seed,
        state={"spot_mult": spots, "spot_base": spots, "wof0_init": min(spots)},
    )
    return {"script_text": "fixed-payoff", "valuation_context": context.to_dict(), "norm_spots": spots}


def test_archived_waterfall_allocates_interactions_and_reconciles_exact_endpoints(monkeypatch):
    monkeypatch.setattr(attribution, "residual_script_from_payload", lambda payload: payload["script_text"])

    def price(_script, ctx, _lifecycle):
        a, b = ctx.state["spot_mult"]
        return (a * b + ctx.T + ctx.r + ctx.seed / 1000
                + sum(asset["q"] + asset["sigma"] for asset in ctx.underlyings))

    monkeypatch.setattr(attribution, "reprice_with_receivables", price)
    before = _archive([1, 1], maturity=2, dividends=[0.02, 0.02], vol=[0.2, 0.2], rate=0.01, seed=42)
    after = _archive([2, 3], maturity=1, dividends=[0.04, 0.05], vol=[0.2, 0.3], rate=0.02, seed=43)
    originals = deepcopy((before, after))
    outcome = attribution.explain_archived_valuations(before, after)

    assert outcome["effects"] == pytest.approx({
        "time_state": -1, "spot": 5, "dividends": 0.05, "volatility": 0.1,
        "correlation": 0, "rates_funding": 0.01, "model_settings": 0.001,
    })
    assert outcome["underlyings"] == [
        pytest.approx({"index": 0, "spot": 2.0, "dividends": 0.02, "volatility": 0}),
        pytest.approx({"index": 1, "spot": 3.0, "dividends": 0.03, "volatility": 0.1}),
    ]
    assert outcome["after"] - outcome["before"] == pytest.approx(fsum(outcome["effects"].values()))
    assert (before, after) == originals


def test_archived_waterfall_requires_matching_contractual_terms():
    before = {"script_text": "fixed-payoff", "frozen_calendar": {"observations": ["2027-12-01"]}}
    after = {**before, "frozen_calendar": {"observations": ["2027-12-02"]}}
    with pytest.raises(ValueError, match="termes contractuels"):
        attribution.explain_archived_valuations(before, after)
