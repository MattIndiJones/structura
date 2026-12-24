"""Risk history uses the selected published revisions and keeps the attribution dated."""

from datetime import date
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, Session, create_engine

from backend.app.api.auth import get_current_user
from backend.app.api.funds import router
from backend.app.db.database import get_session
from backend.app.db.fund_models import Fund, FundPublication, FundRun
from backend.app.db.models import User
from backend.tests.integrity_fixtures import ensure_users


_ROUTE = "/api/funds/1/dashboard/risk"
_PERIOD = {"from_date": "2026-03-01", "to_date": "2026-03-07"}
_DELTA = {"factor": "ABC.PA", "measure": "delta", "unit": "+1 % spot"}
_STOCK = {"portfolio_id": 1, "deal_id": None, "reference": "ABC actions", "position_key": "equity:ABC.PA"}
_OTHER = {"portfolio_id": 2, "deal_id": None, "reference": "ABC couverture", "position_key": "equity:ABC.PA"}
_DEAL = {"portfolio_id": 2, "deal_id": 20, "reference": "BOOKED-20", "position_key": "deal:20"}


def _bucket(*, descriptor=_DELTA, status="COMPLETE", values=(), missing=()):
    signed = [number for _, number in values]
    return {**descriptor, "label": descriptor["factor"], "status": status,
            "net": sum(signed) if signed else None, "gross": sum(map(abs, signed)) if signed else None,
            "contributors": [{**position, "value": number} for position, number in values], "missing": list(missing)}


def _run(session, day, *, buckets=(), covered=0, eligible=0, predecessor=None, publish=True):
    version = predecessor.version + 1 if predecessor else 1
    run = FundRun(fund_id=1, as_of_date=date(2026, 3, day), scope_key=f"2026-03-{day:02d}:fund:close",
                  mode="close", status="COMPLETE", context_hash=f"test-{day}-{version}", created_by=1,
                  context_json="{}",
                  result_json=json.dumps({
                      "risk_by_factor": buckets, "coverage": {"risk": covered, "risk_eligible": eligible},
                      "positions": [_STOCK, _OTHER, _DEAL],
                      "portfolios": [{"id": 1, "name": "Actions à l’arrêté"}, {"id": 2, "name": "Couverture à l’arrêté"}],
                  }))
    session.add(run)
    session.flush()
    if not publish:
        return None
    publication = FundPublication(fund_id=1, run_id=run.id, as_of_date=run.as_of_date, version=version,
                                  supersedes_id=predecessor.id if predecessor else None, published_by=1)
    session.add(publication)
    session.flush()
    return publication


def test_published_risk_catalog_and_selected_series_with_frozen_attribution(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'risk-history.db').as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        ensure_users(session, SimpleNamespace(id=1, entity_id=1), SimpleNamespace(id=2, entity_id=2))
        session.add(Fund(id=1, owner_id=1, entity_id=1, name="Pilote", currency="EUR",
                         cutoff_time="17:30", timezone="Europe/Paris"))
        old = _run(session, 1, buckets=[_bucket(descriptor={**_DELTA, "factor": "obsolete"})])
        alternative = {**_DELTA, "unit": "+2 % spot"}
        first = _run(session, 1, predecessor=old, covered=2, eligible=2, buckets=[
            _bucket(values=[(_STOCK, 5), (_DEAL, -5)]), _bucket(descriptor=alternative, values=[(_STOCK, 10)]),
            _bucket(descriptor={**_DELTA, "measure": "gamma", "unit": "Convexité à 1 % spot"},
                    values=[(_DEAL, 4)]),
        ])
        _run(session, 2, buckets=[_bucket(descriptor={**_DELTA, "factor": "draft-only"})], publish=False)
        _run(session, 3)
        _run(session, 4, covered=1, eligible=2)
        partial = _run(session, 5, covered=1, eligible=2, buckets=[
            _bucket(status="PARTIAL", values=[(_STOCK, 4)], missing=[_OTHER["position_key"]]),
        ])
        _run(session, 6, covered=0, eligible=2, buckets=[
            _bucket(status="UNAVAILABLE", missing=[_STOCK["position_key"], _OTHER["position_key"]]),
        ])
        _run(session, 7, covered=1, eligible=1, buckets=[_bucket(descriptor=alternative, values=[(_STOCK, 8)])])
        first_id, partial_id = first.id, partial.id
        first_run, partial_run = first.run_id, partial.run_id
        owner, foreign = session.get(User, 1), session.get(User, 2)
        session.expunge(owner)
        session.expunge(foreign)
        session.commit()

    def sessions():
        with Session(engine) as session:
            yield session

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = sessions
    app.dependency_overrides[get_current_user] = lambda: owner
    with TestClient(app) as client:
        response = client.get(_ROUTE, params=_PERIOD)
        assert response.status_code == 200, response.text
        catalog = response.json()
        assert catalog["currency"] == "EUR"
        assert len(catalog["days"]) == 6 and catalog["days"][0]["publication_id"] == first_id
        assert {(item["factor"], item["measure"], item["unit"], item["days_count"]) for item in catalog["factors"]} == {
            ("ABC.PA", "delta", "+1 % spot", 3), ("ABC.PA", "delta", "+2 % spot", 2),
            ("ABC.PA", "gamma", "Convexité à 1 % spot", 1),
        }

        selected = {**_PERIOD, **_DELTA}
        response = client.get(_ROUTE, params={**selected, "detail_date": "2026-03-05"})
        assert response.status_code == 200, response.text
        history = response.json()
        assert [row["status"] for row in history["series"]] == [
            "COMPLETE", "NO_PUBLICATION", "NO_EXPOSURE", "NO_EVIDENCE", "PARTIAL", "UNAVAILABLE", "NO_EVIDENCE",
        ]
        assert [(row["net"], row["gross"]) for row in history["series"]] == [
            (0, 10), (None, None), (0, 0), (None, None), (4, 4), (None, None), (None, None),
        ]
        assert history["series"][0]["run_id"] == first_run
        assert history["detail"]["coverage"] == {"covered": 1, "eligible": 2}
        assert history["detail"]["run_id"] == partial_run and history["detail"]["publication_id"] == partial_id
        assert history["detail"]["contributors"] == [{**_STOCK, "portfolio_name": "Actions à l’arrêté", "value": 4}]
        assert history["detail"]["missing"] == [{**_OTHER, "portfolio_name": "Couverture à l’arrêté"}]

        complete = client.get(_ROUTE, params={**selected, "detail_date": "2026-03-01"}).json()["detail"]
        assert complete["contributors"][1] == {**_DEAL, "portfolio_name": "Couverture à l’arrêté", "value": -5}
        unavailable = client.get(_ROUTE, params={**selected, "detail_date": "2026-03-06"}).json()["detail"]
        assert unavailable["missing_count"] == 2
        assert all(item["portfolio_name"] is None for item in unavailable["missing"])
        assert client.get(_ROUTE, params=selected).json()["detail"] is None
        assert client.get(_ROUTE, params={**_PERIOD, "factor": "ABC.PA"}).status_code == 422
        assert client.get(_ROUTE, params={**selected, "detail_date": "2026-03-08"}).status_code == 422
        app.dependency_overrides[get_current_user] = lambda: foreign
        assert client.get(_ROUTE, params=selected).status_code == 404
    engine.dispose()
