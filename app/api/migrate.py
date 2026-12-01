"""Apply pending SQL migrations from ./migrations in file-name order.

Applied versions are recorded in schema_migrations. Each file runs in its own
transaction together with its schema_migrations row, so a failed migration
leaves nothing half-applied. An advisory lock makes concurrent runs (two
deploys, several Kubernetes Job pods) wait for each other instead of racing.
Exit code is non-zero on failure.
"""

import logging
import pathlib

import psycopg
from psycopg.conninfo import make_conninfo

import config
from logging_setup import setup_logging

LOCK_ID = 727_001  # any constant shared by every migrate run

setup_logging(config.LOG_LEVEL)
log = logging.getLogger("migrate")

conninfo = make_conninfo(
    host=config.DB_HOST,
    port=config.DB_PORT,
    dbname=config.DB_NAME,
    user=config.DB_USER,
    password=config.DB_PASSWORD,
    sslmode=config.DB_SSLMODE,
    connect_timeout=10,
    application_name="bank-migrate",
)

migrations_dir = pathlib.Path(__file__).parent / "migrations"


def main():
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version TEXT PRIMARY KEY,"
                " applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            pending = [p for p in sorted(migrations_dir.glob("*.sql")) if p.name not in applied]
            for path in pending:
                log.info("applying migration", extra={"fields": {"version": path.name}})
                with conn.transaction():
                    conn.execute(path.read_text())
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
            log.info("migrations complete", extra={"fields": {"applied": len(pending), "total": len(applied) + len(pending)}})
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))


if __name__ == "__main__":
    main()
