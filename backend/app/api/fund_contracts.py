"""Inputs for the fund ledger and its dated calculations."""
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
RequestKey = Annotated[str, Field(min_length=8, max_length=100)]
Reference = Annotated[str, Field(min_length=1, max_length=200)]
Amount = Annotated[float, Field(ge=-1e15, le=1e15)]
PositiveAmount = Annotated[float, Field(gt=0, le=1e15)]
PortfolioIds = Annotated[list[int], Field(max_length=100)]


class FundInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class FundCreate(FundInput):
    name: Annotated[str, Field(min_length=1, max_length=160)]
    currency: Currency = "EUR"
    timezone: Annotated[str, Field(min_length=1, max_length=80)] = "Europe/Paris"
    cutoff_time: Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")] = "17:30"
    portfolio_ids: PortfolioIds = Field(default_factory=list)
    effective_date: date | None = None


class FundPortfolios(FundInput):
    portfolio_ids: PortfolioIds
    effective_date: date
    request_key: RequestKey | None = None


class FundAllocation(FundInput):
    deal_id: int
    portfolio_id: int
    effective_date: date
    request_key: RequestKey | None = None


class CashEntry(FundInput):
    portfolio_id: int
    currency: Currency
    amount: Amount
    value_date: date
    kind: str
    reference: Reference
    request_key: RequestKey


class CashTransfer(FundInput):
    from_portfolio_id: int
    to_portfolio_id: int
    currency: Currency
    amount: PositiveAmount
    value_date: date
    reference: Reference
    request_key: RequestKey


class SettlementEntry(FundInput):
    portfolio_id: int
    deal_id: int | None = None
    equity_trade_id: int | None = None
    currency: Currency
    amount: Amount
    value_date: date
    kind: Literal["SETTLEMENT", "REDEMPTION", "COUPON"] = "SETTLEMENT"
    coupon_due_date: date | None = None
    reference: Reference
    request_key: RequestKey


class CouponApplication(FundInput):
    receipt_id: Annotated[int, Field(gt=0)]
    due_date: date
    amount: Amount
    request_key: RequestKey


class EquityExecution(FundInput):
    portfolio_id: int
    ticker: Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9.^_=/-]+$")]
    instrument_name: Annotated[str, Field(max_length=160)] = ""
    currency: Currency
    side: Literal["BUY", "SELL"]
    quantity: Annotated[float, Field(gt=0, le=1e9)]
    unit_price: Annotated[float, Field(gt=0, le=1e8)]
    fees: Annotated[float, Field(ge=0, le=1e10)] = 0
    trade_date: date
    settlement_date: date
    broker: Reference
    external_reference: Reference
    request_key: RequestKey


class ExternalMark(FundInput):
    portfolio_id: int
    position_key: Annotated[str, Field(min_length=1, max_length=80)]
    as_of: date
    currency: Currency
    value: Amount
    unit: Literal["percent", "per_share"]
    source: Reference
    quote_type: Literal["mid", "bid", "ask", "indicative", "firm", "close"]
    observed_at: datetime | None = None
    request_key: RequestKey


class RunRequest(FundInput):
    as_of: date
    portfolio_id: int | None = None
    mode: Literal["close", "valuation", "risk", "cash"] = "close"
    refresh: bool = False


class RiskPolicyRequest(FundInput):
    as_of: date
    issuer_pct_max: Annotated[float, Field(gt=0, le=100)] | None = None
    scenario_loss_pct_max: Annotated[float, Field(gt=0, le=100)] | None = None
    cash_floor: Amount | None = None
    request_key: RequestKey


class FundDecisionRequest(FundInput):
    as_of: date
    portfolio_id: int | None = None
    run_id: int | None = None
    subject: Reference
    state: Literal["NOTE", "ACKNOWLEDGED", "RESOLVED"] = "NOTE"
    note: Annotated[str, Field(min_length=1, max_length=600)]
    request_key: RequestKey
