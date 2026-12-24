"""Dated management limits evaluated on the captured fund result."""
from datetime import date

from sqlmodel import Session, select

from ..db.fund_models import FundRiskPolicy


def policy_at(session: Session, fund_id: int, as_of: date) -> FundRiskPolicy | None:
    return session.exec(select(FundRiskPolicy).where(
        FundRiskPolicy.fund_id == fund_id, FundRiskPolicy.effective_date <= as_of,
    ).order_by(FundRiskPolicy.effective_date.desc(), FundRiskPolicy.id.desc())).first()


def _limit(metric: str, label: str, value: float | None, bound: float, unit: str, *, minimum: bool = False) -> dict:
    if value is None:
        status = "NOT_EVALUABLE"
        message = "Données ou périmètre de calcul incomplets."
    else:
        breached = value < bound if minimum else value > bound
        status = "BREACHED" if breached else "OK"
        message = "Seuil dépassé." if breached else "Dans la limite."
    return {"metric": metric, "label": label, "value": value, "limit": bound, "unit": unit,
            "status": status, "message": message,
            "headroom": None if value is None else value - bound if minimum else bound - value}


def evaluate_limits(policy: FundRiskPolicy | None, snapshot: dict) -> list[dict]:
    if policy is None:
        return []
    limits = []
    if policy.issuer_pct_max is not None:
        limits.extend(
            _limit(f"issuer:{row['key']}", f"Émetteur · {row['issuer']}", row.get("pct_nav"),
                   policy.issuer_pct_max, "% actif net")
            for row in snapshot["concentrations"]
        )
    if policy.scenario_loss_pct_max is not None:
        for scenario in snapshot["scenarios"]:
            if scenario["status"] == "NOT_APPLICABLE":
                continue
            change = scenario.get("pct_nav")
            limits.append(_limit(f"stress:{scenario['key']}", scenario["label"],
                                 max(0.0, -change) if change is not None else None,
                                 policy.scenario_loss_pct_max, "% actif net"))
    if policy.cash_floor is not None:
        limits.append(_limit("cash", "Trésorerie confirmée", snapshot["totals"].get("confirmed_cash"),
                             policy.cash_floor, snapshot["currency"], minimum=True))
    return limits
