from datetime import date, datetime
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row

from config import MAX_ROWS, READONLY_URL, STATEMENT_TIMEOUT_MS


def _clean(value):
    """Convert DB types to JSON-friendly ones."""
    if isinstance(value, (datetime, date)):
        return value.isoformat(timespec="minutes") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def connect(url: str = READONLY_URL) -> psycopg.Connection:
    """Open a connection that is read-only at the session level too (defence in depth)."""
    return psycopg.connect(
        url,
        row_factory=dict_row,
        options=(
            "-c default_transaction_read_only=on "
            f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
        ),
    )


def run_query(sql: str, params: dict | None = None, max_rows: int = MAX_ROWS) -> list[dict]:
    """Run a parameterized read-only query and return at most max_rows rows.

    Never build `sql` with string formatting from user input: always pass values via `params`.
    """
    max_rows = min(max_rows, MAX_ROWS)
    with connect() as conn:
        rows = conn.execute(sql, params or {}).fetchmany(max_rows)
    return [{k: _clean(v) for k, v in row.items()} for row in rows]
