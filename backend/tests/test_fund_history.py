"""The pilot can be upgraded from v4 without losing its historical controls."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from backend.app.db.migrations import m0005_funds


@pytest.fixture
def historical_book():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        for table in ("entities", "users", "portfolios", "deals"):
            conn.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql(f"INSERT INTO {table} VALUES (1)")
        m0005_funds.upgrade(conn)
        m0005_funds.upgrade(conn)
        conn.exec_driver_sql("""
            INSERT INTO funds (id, entity_id, owner_id, name, currency, timezone, cutoff_time, created_at)
            VALUES (1, 1, 1, 'Pilote A', 'EUR', 'Europe/Paris', '17:30', '2026-01-01'),
                   (2, 1, 1, 'Pilote B', 'EUR', 'Europe/Paris', '17:30', '2026-01-01')
        """)
        yield conn
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    engine.dispose()


def test_fund_archive_freezes_the_result_and_chains_corrections(historical_book):
    conn = historical_book
    new_run = """
        INSERT INTO fund_runs (id, fund_id, as_of_date, scope_key, mode, context_hash,
                               attempt, status, context_json, result_json, created_at, created_by)
        VALUES (?, 1, '2026-12-23', 'fund:close', 'close', ?, 1, ?, '{}', ?, '2026-12-23', 1)
    """
    new_publication = """
        INSERT INTO fund_publications (fund_id, run_id, as_of_date, version, supersedes_id,
                                       published_at, published_by)
        VALUES (1, ?, '2026-12-23', ?, ?, '2026-12-23', 1)
    """
    conn.exec_driver_sql(new_run, (1, "first", "RUNNING", None))
    with pytest.raises(IntegrityError, match="incompatible"):
        conn.exec_driver_sql(new_publication, (1, 1, None))

    conn.exec_driver_sql("UPDATE fund_runs SET status='COMPLETE', result_json=? WHERE id=1", ('{"nav": 100}',))
    first = conn.exec_driver_sql(new_publication, (1, 1, None)).lastrowid
    with pytest.raises(IntegrityError, match="immuable"):
        conn.exec_driver_sql("UPDATE fund_runs SET result_json='{}' WHERE id=1")
    with pytest.raises(IntegrityError, match="immuable"):
        conn.exec_driver_sql("DELETE FROM fund_publications WHERE id=1")

    conn.exec_driver_sql(new_run, (2, "corrected", "COMPLETE", '{"nav": 110}'))
    with pytest.raises(IntegrityError, match="incompatible"):
        conn.exec_driver_sql(new_publication, (2, 3, first))
    conn.exec_driver_sql(new_publication, (2, 2, first))
    assert conn.exec_driver_sql("SELECT version, run_id, supersedes_id FROM fund_publications ORDER BY version").all() == [
        (1, 1, None), (2, 2, first)
    ]


def test_dated_membership_and_cash_facts_cannot_be_overwritten(historical_book):
    conn = historical_book
    new_link = """
        INSERT INTO fund_portfolio_links (fund_id, portfolio_id, effective_date, created_at, created_by)
        VALUES (?, 1, ?, '2026-12-23', 1)
    """
    conn.exec_driver_sql(new_link, (1, "2026-01-01"))
    with pytest.raises(IntegrityError, match="rattaché"):
        conn.exec_driver_sql(new_link, (2, "2026-02-01"))
    conn.exec_driver_sql("""
        UPDATE fund_portfolio_links SET ended_on='2026-03-01', ended_at='2026-02-23', ended_by=1
        WHERE fund_id=1
    """)
    with pytest.raises(IntegrityError, match="clôturé"):
        conn.exec_driver_sql("UPDATE fund_portfolio_links SET ended_on='2026-03-03' WHERE fund_id=1")
    with pytest.raises(IntegrityError, match="rattaché"):
        conn.exec_driver_sql(new_link, (2, "2026-02-28"))
    conn.exec_driver_sql(new_link, (2, "2026-03-01"))

    new_cash = """
        INSERT INTO fund_cash_movements (fund_id, portfolio_id, currency, amount, kind, effective_date,
                                         recorded_at, created_by, reference, request_key)
        VALUES (1, 1, 'EUR', ?, 'OPENING', '2026-01-01', '2026-01-01', 1, 'Dotation', 'opening-1')
    """
    conn.exec_driver_sql(new_cash, (1000,))
    with pytest.raises(IntegrityError, match="immuable"):
        conn.exec_driver_sql(new_cash.replace("INSERT INTO", "INSERT OR REPLACE INTO"), (2000,))
    assert conn.exec_driver_sql("SELECT amount FROM fund_cash_movements").scalar_one() == 1000


def test_limit_policy_can_be_cleared_without_rewriting_history(historical_book):
    conn = historical_book
    new_policy = """
        INSERT INTO fund_risk_policies (fund_id, effective_date, issuer_pct_max, scenario_loss_pct_max,
                                        cash_floor, request_key, created_at, created_by)
        VALUES (1, ?, ?, ?, ?, ?, '2026-03-20', 1)
    """
    conn.exec_driver_sql(new_policy, ("2026-03-20", 25, 30, -1000, "first-policy"))
    with pytest.raises(IntegrityError, match="ck_fund_risk_issuer_limit"):
        conn.exec_driver_sql(new_policy, ("2026-03-21", 101, 30, None, "invalid-policy"))
    with pytest.raises(IntegrityError, match="immuable"):
        conn.exec_driver_sql("UPDATE fund_risk_policies SET issuer_pct_max=10 WHERE request_key='first-policy'")
    conn.exec_driver_sql(new_policy, ("2026-03-21", None, None, None, "clear-policy"))
    assert conn.exec_driver_sql("""
        SELECT issuer_pct_max, scenario_loss_pct_max, cash_floor FROM fund_risk_policies ORDER BY effective_date
    """).all() == [(25, 30, -1000), (None, None, None)]


def test_fund_decision_status_is_appended_without_rewriting_the_note(historical_book):
    conn = historical_book
    new_decision = """
        INSERT INTO fund_decisions (fund_id, effective_date, subject, state, note, request_key, created_at, created_by)
        VALUES (1, ?, 'Alerte de trésorerie', ?, ?, ?, '2026-03-20', 1)
    """
    conn.exec_driver_sql(new_decision, ("2026-03-20", "NOTE", "Rapprochement demandé", "decision-initiale"))
    with pytest.raises(IntegrityError, match="immuable"):
        conn.exec_driver_sql("UPDATE fund_decisions SET state='RESOLVED' WHERE request_key='decision-initiale'")
    with pytest.raises(IntegrityError, match="ck_fund_decision_state"):
        conn.exec_driver_sql(new_decision, ("2026-03-21", "OPEN", "Statut invalide", "decision-invalide"))
    conn.exec_driver_sql(new_decision, ("2026-03-21", "RESOLVED", "Solde confirmé", "decision-resolution"))
    assert conn.exec_driver_sql("SELECT state, note FROM fund_decisions ORDER BY effective_date").all() == [
        ("NOTE", "Rapprochement demandé"), ("RESOLVED", "Solde confirmé"),
    ]
