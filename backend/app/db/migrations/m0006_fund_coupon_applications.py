"""Store coupon applications independently of the immutable bank receipt."""

VERSION = 6
NAME = "Rapprochement des coupons par échéance"


def ensure_integrity(conn):
    for action in ("UPDATE", "DELETE"):
        conn.exec_driver_sql(f"""
            CREATE TRIGGER IF NOT EXISTS fund_coupon_applications_no_{action.lower()}
            BEFORE {action} ON fund_coupon_applications
            BEGIN SELECT RAISE(ABORT, 'Affectation de coupon immuable'); END
        """)
    conn.exec_driver_sql("""
        CREATE TRIGGER IF NOT EXISTS fund_coupon_applications_insert_check
        BEFORE INSERT ON fund_coupon_applications
        WHEN NOT EXISTS (
            SELECT 1 FROM fund_cash_movements m
            WHERE m.id = NEW.receipt_id AND m.fund_id = NEW.fund_id
              AND m.kind = 'COUPON' AND m.deal_id IS NOT NULL AND m.amount * NEW.amount > 0
              AND ABS(NEW.amount) + COALESCE((
                SELECT SUM(ABS(amount)) FROM fund_coupon_applications WHERE receipt_id = m.id
              ), 0) <= ABS(m.amount) + 0.000001
        ) OR EXISTS (
            SELECT 1 FROM fund_coupon_applications
            WHERE id = NEW.id OR (fund_id = NEW.fund_id AND request_key = NEW.request_key)
        )
        BEGIN SELECT RAISE(ABORT, 'Affectation du reçu de coupon invalide'); END
    """)


def upgrade(conn):
    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS fund_coupon_applications (
            id INTEGER PRIMARY KEY,
            fund_id INTEGER NOT NULL REFERENCES funds(id),
            receipt_id INTEGER NOT NULL REFERENCES fund_cash_movements(id),
            due_date DATE NOT NULL,
            amount FLOAT NOT NULL,
            request_key VARCHAR NOT NULL,
            created_by INTEGER NOT NULL REFERENCES users(id),
            created_at DATETIME NOT NULL,
            CONSTRAINT uq_fund_coupon_application_request UNIQUE (fund_id, request_key),
            CONSTRAINT ck_fund_coupon_application_nonzero CHECK (amount != 0)
        )
    """)
    conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS ix_fund_coupon_applications_receipt_id
        ON fund_coupon_applications (receipt_id)
    """)
    ensure_integrity(conn)
