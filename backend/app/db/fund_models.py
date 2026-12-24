"""Fund attribution, treasury, and archived daily valuation evidence."""

from datetime import date, datetime

from sqlalchemy import CheckConstraint, Column, DDL, Index, Text, UniqueConstraint, event, text
from sqlmodel import Field, SQLModel

from .migrations.m0005_funds import integrity_statements


class Fund(SQLModel, table=True):
    __tablename__ = "funds"
    __table_args__ = (UniqueConstraint("entity_id", "name", name="uq_fund_entity_name"),)

    id: int | None = Field(default=None, primary_key=True)
    entity_id: int = Field(foreign_key="entities.id", index=True)
    owner_id: int = Field(foreign_key="users.id")
    name: str
    currency: str
    timezone: str
    cutoff_time: str
    created_at: datetime = Field(default_factory=datetime.utcnow)


class FundRiskPolicy(SQLModel, table=True):
    """Dated fund limits; an explicit observation can clear configured limits."""

    __tablename__ = "fund_risk_policies"
    __table_args__ = (
        UniqueConstraint("fund_id", "request_key", name="uq_fund_risk_policy_request"),
        Index("ix_fund_risk_policies_fund_date", "fund_id", "effective_date"),
        CheckConstraint("issuer_pct_max IS NULL OR (issuer_pct_max > 0 AND issuer_pct_max <= 100)",
                        name="ck_fund_risk_issuer_limit"),
        CheckConstraint("scenario_loss_pct_max IS NULL OR (scenario_loss_pct_max > 0 AND scenario_loss_pct_max <= 100)",
                        name="ck_fund_risk_scenario_limit"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    effective_date: date
    issuer_pct_max: float | None = None
    scenario_loss_pct_max: float | None = None
    cash_floor: float | None = None
    request_key: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: int = Field(foreign_key="users.id")


class FundPortfolioLink(SQLModel, table=True):
    """Portfolio's membership during [effective_date, ended_on)."""

    __tablename__ = "fund_portfolio_links"
    __table_args__ = (
        Index("ix_fund_portfolio_links_fund_date", "fund_id", "effective_date"),
        Index("ix_fund_portfolio_links_portfolio_date", "portfolio_id", "effective_date"),
        Index("uq_fund_portfolio_open_link", "portfolio_id", unique=True,
              sqlite_where=text("ended_on IS NULL")),
        CheckConstraint("ended_on IS NULL OR ended_on > effective_date", name="ck_fund_portfolio_dates"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    portfolio_id: int = Field(foreign_key="portfolios.id")
    effective_date: date
    ended_on: date | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: int = Field(foreign_key="users.id")
    ended_at: datetime | None = None
    ended_by: int | None = Field(default=None, foreign_key="users.id")


class FundDealAllocation(SQLModel, table=True):
    """Full economic attribution of an executed Deal, independent of Risk views."""

    __tablename__ = "fund_deal_allocations"
    __table_args__ = (
        UniqueConstraint("deal_id", name="uq_fund_economic_deal"),
        Index("ix_fund_deal_allocations_scope_date", "fund_id", "portfolio_id", "effective_date"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    portfolio_id: int = Field(foreign_key="portfolios.id")
    deal_id: int = Field(foreign_key="deals.id")
    effective_date: date
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: int = Field(foreign_key="users.id")


class FundEquityTrade(SQLModel, table=True):
    """A spot equity transaction in units and local price per share."""

    __tablename__ = "fund_equity_trades"
    __table_args__ = (
        UniqueConstraint("fund_id", "request_key", name="uq_fund_equity_request"),
        UniqueConstraint("fund_id", "broker", "external_reference", name="uq_fund_equity_external_execution"),
        Index("ix_fund_equity_trades_scope_date", "fund_id", "portfolio_id", "trade_date"),
        CheckConstraint("side IN ('BUY', 'SELL')", name="ck_fund_equity_side"),
        CheckConstraint("quantity > 0 AND unit_price > 0 AND fees >= 0", name="ck_fund_equity_economics"),
        CheckConstraint("settlement_date >= trade_date", name="ck_fund_equity_dates"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    portfolio_id: int = Field(foreign_key="portfolios.id")
    ticker: str
    instrument_name: str
    currency: str
    side: str
    quantity: float
    unit_price: float
    fees: float = 0.0
    trade_date: date
    settlement_date: date
    broker: str
    external_reference: str
    request_key: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: int = Field(foreign_key="users.id")


class FundCashMovement(SQLModel, table=True):
    """A confirmed cash movement with signed amount in the pocket currency."""

    __tablename__ = "fund_cash_movements"
    __table_args__ = (
        UniqueConstraint("fund_id", "request_key", name="uq_fund_cash_request"),
        Index("ix_fund_cash_movements_scope_date", "fund_id", "portfolio_id", "effective_date"),
        CheckConstraint("amount != 0", name="ck_fund_cash_nonzero"),
        CheckConstraint("deal_id IS NULL OR equity_trade_id IS NULL", name="ck_fund_cash_one_transaction"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    portfolio_id: int = Field(foreign_key="portfolios.id")
    currency: str
    amount: float
    kind: str
    effective_date: date
    recorded_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: int = Field(foreign_key="users.id")
    reference: str
    request_key: str
    deal_id: int | None = Field(default=None, foreign_key="deals.id", index=True)
    equity_trade_id: int | None = Field(default=None, foreign_key="fund_equity_trades.id", index=True)
    transfer_key: str | None = Field(default=None, index=True)


class FundCouponApplication(SQLModel, table=True):
    """Signed allocation of a bank receipt to a dated coupon of the same deal."""

    __tablename__ = "fund_coupon_applications"
    __table_args__ = (
        UniqueConstraint("fund_id", "request_key", name="uq_fund_coupon_application_request"),
        CheckConstraint("amount != 0", name="ck_fund_coupon_application_nonzero"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    receipt_id: int = Field(foreign_key="fund_cash_movements.id", index=True)
    due_date: date
    amount: float
    request_key: str
    created_by: int = Field(foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)


class FundExternalMark(SQLModel, table=True):
    """An append-only external valuation observation scoped to a fund position."""

    __tablename__ = "fund_external_marks"
    __table_args__ = (
        UniqueConstraint("fund_id", "request_key", name="uq_fund_external_mark_request"),
        Index("ix_fund_external_marks_scope_date", "fund_id", "portfolio_id", "as_of_date", "position_key"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    portfolio_id: int = Field(foreign_key="portfolios.id")
    position_key: str
    value: float
    unit: str
    currency: str
    as_of_date: date
    observed_at: datetime
    source: str
    quote_type: str
    request_key: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: int = Field(foreign_key="users.id")


class FundRun(SQLModel, table=True):
    """One context-bound calculation attempt. Terminal facts are immutable."""

    __tablename__ = "fund_runs"
    __table_args__ = (
        UniqueConstraint("fund_id", "scope_key", "context_hash", "attempt", name="uq_fund_run_attempt"),
        Index("ix_fund_runs_scope_date", "fund_id", "portfolio_id", "as_of_date"),
        CheckConstraint("attempt >= 1", name="ck_fund_run_attempt"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    portfolio_id: int | None = Field(default=None, foreign_key="portfolios.id")
    as_of_date: date
    scope_key: str
    mode: str = "close"
    context_hash: str
    attempt: int = 1
    status: str = "QUEUED"
    context_json: str = Field(sa_column=Column(Text, nullable=False))
    result_json: str | None = Field(default=None, sa_column=Column(Text))
    error: str | None = Field(default=None, sa_column=Column(Text))
    created_at: datetime = Field(default_factory=datetime.utcnow)
    completed_at: datetime | None = None
    created_by: int = Field(foreign_key="users.id")


class FundDecision(SQLModel, table=True):
    """Append-only operational notes and decisions associated with a fund."""

    __tablename__ = "fund_decisions"
    __table_args__ = (
        UniqueConstraint("fund_id", "request_key", name="uq_fund_decision_request"),
        Index("ix_fund_decisions_fund_date", "fund_id", "effective_date", "created_at"),
        CheckConstraint("state IN ('NOTE', 'ACKNOWLEDGED', 'RESOLVED')", name="ck_fund_decision_state"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    portfolio_id: int | None = Field(default=None, foreign_key="portfolios.id")
    run_id: int | None = Field(default=None, foreign_key="fund_runs.id")
    effective_date: date
    subject: str
    state: str
    note: str = Field(sa_column=Column(Text, nullable=False))
    request_key: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: int = Field(foreign_key="users.id")


class FundPublication(SQLModel, table=True):
    """Versioned frozen publication; corrections append with a predecessor."""

    __tablename__ = "fund_publications"
    __table_args__ = (
        UniqueConstraint("fund_id", "as_of_date", "version", name="uq_fund_publication_version"),
        UniqueConstraint("run_id", name="uq_fund_publication_run"),
        UniqueConstraint("supersedes_id", name="uq_fund_publication_successor"),
        CheckConstraint("version >= 1", name="ck_fund_publication_version"),
    )

    id: int | None = Field(default=None, primary_key=True)
    fund_id: int = Field(foreign_key="funds.id")
    run_id: int = Field(foreign_key="fund_runs.id")
    as_of_date: date
    version: int
    supersedes_id: int | None = Field(default=None, foreign_key="fund_publications.id")
    published_at: datetime = Field(default_factory=datetime.utcnow)
    published_by: int = Field(foreign_key="users.id")


for _table, _sql in integrity_statements():
    event.listen(SQLModel.metadata.tables[_table], "after_create", DDL(_sql).execute_if(dialect="sqlite"))
