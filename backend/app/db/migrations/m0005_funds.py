"""Add fund administration and freeze the pilot's historical evidence."""

VERSION = 5
NAME = "Fonds et arrêtés historisés"


_LOCKED_FACTS = {
    "fund_deal_allocations": "deal_id = NEW.deal_id",
    "fund_equity_trades": (
        "fund_id = NEW.fund_id AND (request_key = NEW.request_key OR "
        "(broker = NEW.broker AND external_reference = NEW.external_reference))"
    ),
    "fund_cash_movements": "fund_id = NEW.fund_id AND request_key = NEW.request_key",
    "fund_external_marks": "fund_id = NEW.fund_id AND request_key = NEW.request_key",
    "fund_risk_policies": "fund_id = NEW.fund_id AND request_key = NEW.request_key",
    "fund_decisions": "fund_id = NEW.fund_id AND request_key = NEW.request_key",
    "fund_publications": (
        "run_id = NEW.run_id OR supersedes_id = NEW.supersedes_id OR "
        "(fund_id = NEW.fund_id AND as_of_date = NEW.as_of_date AND version = NEW.version)"
    ),
}


def integrity_statements():
    for table, duplicate in _LOCKED_FACTS.items():
        for action in ("UPDATE", "DELETE"):
            yield table, f"""
                CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()}
                BEFORE {action} ON {table}
                BEGIN SELECT RAISE(ABORT, 'Preuve de fonds immuable'); END
            """
        # SQLite REPLACE may bypass DELETE triggers when recursive_triggers is off.
        yield table, f"""
            CREATE TRIGGER IF NOT EXISTS {table}_no_replace
            BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM {table} WHERE id = NEW.id OR ({duplicate}))
            BEGIN SELECT RAISE(ABORT, 'Preuve de fonds immuable'); END
        """

    yield "fund_portfolio_links", """
        CREATE TRIGGER IF NOT EXISTS fund_portfolio_links_no_overlap
        BEFORE INSERT ON fund_portfolio_links
        WHEN EXISTS (
            SELECT 1 FROM fund_portfolio_links
            WHERE id = NEW.id OR (
                portfolio_id = NEW.portfolio_id
                AND (ended_on IS NULL OR NEW.effective_date < ended_on)
                AND (NEW.ended_on IS NULL OR effective_date < NEW.ended_on)
            )
        )
        BEGIN SELECT RAISE(ABORT, 'Portefeuille déjà rattaché sur cette période'); END
    """
    yield "fund_portfolio_links", """
        CREATE TRIGGER IF NOT EXISTS fund_portfolio_links_close_only
        BEFORE UPDATE ON fund_portfolio_links
        WHEN OLD.id IS NOT NEW.id OR OLD.fund_id IS NOT NEW.fund_id
            OR OLD.portfolio_id IS NOT NEW.portfolio_id
            OR OLD.effective_date IS NOT NEW.effective_date
            OR OLD.created_at IS NOT NEW.created_at OR OLD.created_by IS NOT NEW.created_by
            OR OLD.ended_on IS NOT NULL OR NEW.ended_on IS NULL
            OR NEW.ended_at IS NULL OR NEW.ended_by IS NULL
        BEGIN SELECT RAISE(ABORT, 'Le rattachement ne peut être que clôturé et daté'); END
    """
    yield "fund_portfolio_links", """
        CREATE TRIGGER IF NOT EXISTS fund_portfolio_links_no_delete
        BEFORE DELETE ON fund_portfolio_links
        BEGIN SELECT RAISE(ABORT, 'Rattachement historique immuable'); END
    """

    frozen = ("id fund_id portfolio_id as_of_date scope_key mode context_hash attempt "
              "context_json created_at created_by").split()
    changed = " OR ".join(f"OLD.{field} IS NOT NEW.{field}" for field in frozen)
    yield "fund_runs", f"""
        CREATE TRIGGER IF NOT EXISTS fund_runs_frozen_context
        BEFORE UPDATE ON fund_runs
        WHEN {changed} OR lower(OLD.status) IN
            ('completed', 'complete', 'succeeded', 'done', 'partial', 'failed', 'interrupted', 'cancelled')
        BEGIN SELECT RAISE(ABORT, 'Contexte ou résultat de calcul immuable'); END
    """
    yield "fund_runs", """
        CREATE TRIGGER IF NOT EXISTS fund_runs_no_delete
        BEFORE DELETE ON fund_runs
        BEGIN SELECT RAISE(ABORT, 'Historique de calcul immuable'); END
    """
    yield "fund_runs", """
        CREATE TRIGGER IF NOT EXISTS fund_runs_no_replace
        BEFORE INSERT ON fund_runs
        WHEN EXISTS (SELECT 1 FROM fund_runs WHERE id = NEW.id OR (
            fund_id = NEW.fund_id AND scope_key = NEW.scope_key
            AND context_hash = NEW.context_hash AND attempt = NEW.attempt
        ))
        BEGIN SELECT RAISE(ABORT, 'Historique de calcul immuable'); END
    """

    yield "fund_publications", """
        CREATE TRIGGER IF NOT EXISTS fund_publications_version_chain
        BEFORE INSERT ON fund_publications
        WHEN NOT EXISTS (SELECT 1 FROM fund_runs WHERE id = NEW.run_id
            AND fund_id = NEW.fund_id AND as_of_date = NEW.as_of_date
            AND portfolio_id IS NULL AND mode = 'close' AND result_json IS NOT NULL
            AND lower(status) IN ('completed', 'complete', 'succeeded', 'done'))
          OR (NEW.version = 1 AND NEW.supersedes_id IS NOT NULL)
          OR (NEW.version > 1 AND NOT EXISTS (SELECT 1 FROM fund_publications WHERE id = NEW.supersedes_id
              AND fund_id = NEW.fund_id AND as_of_date = NEW.as_of_date AND version = NEW.version - 1))
        BEGIN SELECT RAISE(ABORT, 'Version ou calcul de publication incompatible'); END
    """


def ensure_integrity(conn):
    if not conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name='fund_publications' AND type='table'").first():
        return
    for _, sql in integrity_statements():
        conn.exec_driver_sql(sql)


def upgrade(conn):
    for sql in _SCHEMA:
        conn.exec_driver_sql(sql)
    ensure_integrity(conn)


# SQL frozen at v5. Keep older migration code independent of future model edits.
_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS funds (
        id INTEGER NOT NULL,
        entity_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        name VARCHAR NOT NULL,
        currency VARCHAR NOT NULL,
        timezone VARCHAR NOT NULL,
        cutoff_time VARCHAR NOT NULL,
        created_at DATETIME NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_entity_name UNIQUE (entity_id, name),
        FOREIGN KEY(entity_id) REFERENCES entities (id),
        FOREIGN KEY(owner_id) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_funds_entity_id ON funds (entity_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_risk_policies (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        effective_date DATE NOT NULL,
        issuer_pct_max FLOAT,
        scenario_loss_pct_max FLOAT,
        cash_floor FLOAT,
        request_key VARCHAR NOT NULL,
        created_at DATETIME NOT NULL,
        created_by INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_risk_policy_request UNIQUE (fund_id, request_key),
        CONSTRAINT ck_fund_risk_issuer_limit CHECK (issuer_pct_max IS NULL OR (issuer_pct_max > 0 AND issuer_pct_max <= 100)),
        CONSTRAINT ck_fund_risk_scenario_limit CHECK (scenario_loss_pct_max IS NULL OR (scenario_loss_pct_max > 0 AND scenario_loss_pct_max <= 100)),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(created_by) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_risk_policies_fund_date ON fund_risk_policies (fund_id, effective_date)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_portfolio_links (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        portfolio_id INTEGER NOT NULL,
        effective_date DATE NOT NULL,
        ended_on DATE,
        created_at DATETIME NOT NULL,
        created_by INTEGER NOT NULL,
        ended_at DATETIME,
        ended_by INTEGER,
        PRIMARY KEY (id),
        CONSTRAINT ck_fund_portfolio_dates CHECK (ended_on IS NULL OR ended_on > effective_date),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(portfolio_id) REFERENCES portfolios (id),
        FOREIGN KEY(created_by) REFERENCES users (id),
        FOREIGN KEY(ended_by) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_portfolio_links_fund_date ON fund_portfolio_links (fund_id, effective_date)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_portfolio_links_portfolio_date ON fund_portfolio_links (portfolio_id, effective_date)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_portfolio_open_link ON fund_portfolio_links (portfolio_id) WHERE ended_on IS NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_deal_allocations (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        portfolio_id INTEGER NOT NULL,
        deal_id INTEGER NOT NULL,
        effective_date DATE NOT NULL,
        created_at DATETIME NOT NULL,
        created_by INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_economic_deal UNIQUE (deal_id),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(portfolio_id) REFERENCES portfolios (id),
        FOREIGN KEY(deal_id) REFERENCES deals (id),
        FOREIGN KEY(created_by) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_deal_allocations_scope_date ON fund_deal_allocations (fund_id, portfolio_id, effective_date)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_equity_trades (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        portfolio_id INTEGER NOT NULL,
        ticker VARCHAR NOT NULL,
        instrument_name VARCHAR NOT NULL,
        currency VARCHAR NOT NULL,
        side VARCHAR NOT NULL,
        quantity FLOAT NOT NULL,
        unit_price FLOAT NOT NULL,
        fees FLOAT NOT NULL,
        trade_date DATE NOT NULL,
        settlement_date DATE NOT NULL,
        broker VARCHAR NOT NULL,
        external_reference VARCHAR NOT NULL,
        request_key VARCHAR NOT NULL,
        created_at DATETIME NOT NULL,
        created_by INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_equity_request UNIQUE (fund_id, request_key),
        CONSTRAINT uq_fund_equity_external_execution UNIQUE (fund_id, broker, external_reference),
        CONSTRAINT ck_fund_equity_side CHECK (side IN ('BUY', 'SELL')),
        CONSTRAINT ck_fund_equity_economics CHECK (quantity > 0 AND unit_price > 0 AND fees >= 0),
        CONSTRAINT ck_fund_equity_dates CHECK (settlement_date >= trade_date),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(portfolio_id) REFERENCES portfolios (id),
        FOREIGN KEY(created_by) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_equity_trades_scope_date ON fund_equity_trades (fund_id, portfolio_id, trade_date)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_external_marks (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        portfolio_id INTEGER NOT NULL,
        position_key VARCHAR NOT NULL,
        value FLOAT NOT NULL,
        unit VARCHAR NOT NULL,
        currency VARCHAR NOT NULL,
        as_of_date DATE NOT NULL,
        observed_at DATETIME NOT NULL,
        source VARCHAR NOT NULL,
        quote_type VARCHAR NOT NULL,
        request_key VARCHAR NOT NULL,
        created_at DATETIME NOT NULL,
        created_by INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_external_mark_request UNIQUE (fund_id, request_key),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(portfolio_id) REFERENCES portfolios (id),
        FOREIGN KEY(created_by) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_external_marks_scope_date ON fund_external_marks (fund_id, portfolio_id, as_of_date, position_key)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_runs (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        portfolio_id INTEGER,
        as_of_date DATE NOT NULL,
        scope_key VARCHAR NOT NULL,
        mode VARCHAR NOT NULL,
        context_hash VARCHAR NOT NULL,
        attempt INTEGER NOT NULL,
        status VARCHAR NOT NULL,
        context_json TEXT NOT NULL,
        result_json TEXT,
        error TEXT,
        created_at DATETIME NOT NULL,
        completed_at DATETIME,
        created_by INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_run_attempt UNIQUE (fund_id, scope_key, context_hash, attempt),
        CONSTRAINT ck_fund_run_attempt CHECK (attempt >= 1),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(portfolio_id) REFERENCES portfolios (id),
        FOREIGN KEY(created_by) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_runs_scope_date ON fund_runs (fund_id, portfolio_id, as_of_date)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_decisions (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        portfolio_id INTEGER,
        run_id INTEGER,
        effective_date DATE NOT NULL,
        subject VARCHAR NOT NULL,
        state VARCHAR NOT NULL,
        note TEXT NOT NULL,
        request_key VARCHAR NOT NULL,
        created_at DATETIME NOT NULL,
        created_by INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_decision_request UNIQUE (fund_id, request_key),
        CONSTRAINT ck_fund_decision_state CHECK (state IN ('NOTE', 'ACKNOWLEDGED', 'RESOLVED')),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(portfolio_id) REFERENCES portfolios (id),
        FOREIGN KEY(run_id) REFERENCES fund_runs (id),
        FOREIGN KEY(created_by) REFERENCES users (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_decisions_fund_date ON fund_decisions (fund_id, effective_date, created_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_cash_movements (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        portfolio_id INTEGER NOT NULL,
        currency VARCHAR NOT NULL,
        amount FLOAT NOT NULL,
        kind VARCHAR NOT NULL,
        effective_date DATE NOT NULL,
        recorded_at DATETIME NOT NULL,
        created_by INTEGER NOT NULL,
        reference VARCHAR NOT NULL,
        request_key VARCHAR NOT NULL,
        deal_id INTEGER,
        equity_trade_id INTEGER,
        transfer_key VARCHAR,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_cash_request UNIQUE (fund_id, request_key),
        CONSTRAINT ck_fund_cash_nonzero CHECK (amount != 0),
        CONSTRAINT ck_fund_cash_one_transaction CHECK (deal_id IS NULL OR equity_trade_id IS NULL),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(portfolio_id) REFERENCES portfolios (id),
        FOREIGN KEY(created_by) REFERENCES users (id),
        FOREIGN KEY(deal_id) REFERENCES deals (id),
        FOREIGN KEY(equity_trade_id) REFERENCES fund_equity_trades (id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_cash_movements_deal_id ON fund_cash_movements (deal_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_cash_movements_equity_trade_id ON fund_cash_movements (equity_trade_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_cash_movements_scope_date ON fund_cash_movements (fund_id, portfolio_id, effective_date)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_fund_cash_movements_transfer_key ON fund_cash_movements (transfer_key)
    """,
    """
    CREATE TABLE IF NOT EXISTS fund_publications (
        id INTEGER NOT NULL,
        fund_id INTEGER NOT NULL,
        run_id INTEGER NOT NULL,
        as_of_date DATE NOT NULL,
        version INTEGER NOT NULL,
        supersedes_id INTEGER,
        published_at DATETIME NOT NULL,
        published_by INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_fund_publication_version UNIQUE (fund_id, as_of_date, version),
        CONSTRAINT uq_fund_publication_run UNIQUE (run_id),
        CONSTRAINT uq_fund_publication_successor UNIQUE (supersedes_id),
        CONSTRAINT ck_fund_publication_version CHECK (version >= 1),
        FOREIGN KEY(fund_id) REFERENCES funds (id),
        FOREIGN KEY(run_id) REFERENCES fund_runs (id),
        FOREIGN KEY(supersedes_id) REFERENCES fund_publications (id),
        FOREIGN KEY(published_by) REFERENCES users (id)
    )
    """,
)
