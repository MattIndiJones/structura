"""Store immutable hedge runs, market snapshots and reusable instrument marks."""

VERSION = 4
NAME = "Études de couverture"


def upgrade(conn):
    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS hedge_study_runs (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            parent_id INTEGER REFERENCES hedge_study_runs(id),
            label VARCHAR NOT NULL, status VARCHAR NOT NULL, progress VARCHAR NOT NULL,
            request_json TEXT NOT NULL, tape_json TEXT, result_json TEXT,
            created_at DATETIME NOT NULL
        )
    """)
    conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS ix_hedge_study_runs_owner_id ON hedge_study_runs (owner_id)
    """)
    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS hedge_price_records (
            owner_id INTEGER NOT NULL REFERENCES users(id), key VARCHAR NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY (owner_id, key)
        )
    """)
