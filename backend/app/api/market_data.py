"""Market data API endpoints — Yahoo Finance vol, dividends, correlations, historical prices."""
from datetime import date
from typing import Annotated, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select
from ..db.database import get_session
from ..db.models import Underlying, User
from ..services.market_data import dividend_profile, load_hist_vol, load_hist_prices
from ..services.common_market import configured_root, fixing, index_underlyings, observed_underlyings
from .auth import get_current_user
from .contracts import ContractRoute, returns
from .responses import HistoricalPrices, RealizedMarket, UnderlyingGroup

router = APIRouter(
    prefix="/api/finance", tags=["market-data"], route_class=ContractRoute,
    dependencies=[Depends(get_current_user)],
)


@router.get("/hist_vol", responses=returns(RealizedMarket))
async def hist_vol_endpoint(
    tickers: str,
    period: str = "1y",
    asof: Optional[str] = None,
    window_days: int | None = None,
    session_aware: bool = False,
):
    """Load realized vol/correlation for a current or historical as-of date."""
    tks = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    if not tks:
        return {"error": "Aucun ticker fourni"}
    return load_hist_vol(tks, period, asof=asof, window_days=window_days,
                         **({'session_aware': True} if session_aware else {}))


@router.get("/hist_prices", responses=returns(HistoricalPrices))
async def hist_prices_endpoint(
    tickers: str, start: str = "2010-01-01", end: Optional[str] = None
):
    """Load daily close prices for backtest replay."""
    tks = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    if not tks:
        return {"error": "Aucun ticker fourni"}
    return load_hist_prices(tks, start, end, allow_partial=True)


@router.get("/underlyings", responses=returns(list[UnderlyingGroup]))
def list_underlyings_endpoint(
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    """Le catalogue de sous-jacents, groupé et trié alphabétiquement.

    Sert les listes déroulantes du Pricer et du module RFQ. Seuls les titres
    actifs sortent : désactiver vaut retrait des menus sans perdre l'historique
    des produits qui s'y réfèrent.
    """
    rows = session.exec(
        select(Underlying).order_by(Underlying.group_name, Underlying.label)
    ).all()
    groupes: dict[str, list] = {}
    for u in rows:
        if not u.active:
            continue
        groupes.setdefault(u.group_name, []).append(
            {"ticker": u.ticker, "label": u.label, "ccy": u.ccy, "asset_class": u.asset_class})
    if root := configured_root():
        try:
            registered = {row.ticker for row in rows}
            for group, items in observed_underlyings(root).items():
                groupes.setdefault(group, []).extend(item for item in items if item["ticker"] not in registered)
            if indices := index_underlyings(root):
                existing = {item["ticker"] for item in indices}
                groupes = {key: [item for item in group if item["ticker"] not in existing] for key, group in groupes.items()}
                groupes["Indices QISTRA"] = indices
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(503, f"Référentiel commun indisponible : {exc}") from None
    return [{"group": g, "items": groupes[g]} for g in sorted(groupes) if groupes[g]]


@router.get("/common-fixing")
def common_fixing(ticker: str, day: date, version: str | None = None):
    root = configured_root()
    if root is None:
        raise HTTPException(503, "Profil de recette du référentiel non configuré.")
    try:
        return fixing(root, ticker.strip().upper(), day, version=version)
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/dividends")
def dividend_profile_endpoint(
    ticker: str,
    current: Annotated[User, Depends(get_current_user)],
    asof: Optional[str] = None,
    window_years: float = 1.0,
):
    """Rendement de dividende d'un titre, à une date quelconque.

    Le paramètre asof permet de valoriser un produit en cours de vie avec le
    dividende qui avait cours à cette date-là — ce que le champ instantané de
    Yahoo, qui ne connaît qu'aujourd'hui, ne sait pas faire.
    """
    return dividend_profile(ticker, asof, window_years)
