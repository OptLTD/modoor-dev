"""Base module migrations (legacy table names)."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection


def _has_table(conn: Connection, name: str) -> bool:
    try:
        return inspect(conn).has_table(name)
    except Exception:  # noqa: BLE001
        return False


def migrate(conn: Connection) -> None:
    """Move the legacy ``base_tbl`` table to ``base_table``.

    ``init_db`` runs ``Base.metadata.create_all`` before module migrations, so
    on an existing database ``base_table`` already exists by the time this
    runs. Copy the old rows, then drop the legacy table in the same transaction.
    """
    if not _has_table(conn, "base_tbl"):
        return
    if not _has_table(conn, "base_table"):
        conn.execute(text("ALTER TABLE base_tbl RENAME TO base_table"))
        return

    conn.execute(
        text(
            """
            INSERT INTO base_table (
                id, tenant, model, "using", level, data, updated_at
            )
            SELECT
                a.id, a.tenant, a.model, a."using", a.level, a.data,
                a.updated_at
            FROM base_tbl a
            WHERE NOT EXISTS (
                SELECT 1
                FROM base_table b
                WHERE b.id = a.id
                   OR (
                       b.tenant = a.tenant
                       AND b.model = a.model
                       AND b."using" = a."using"
                       AND b.level = a.level
                   )
            )
            """
        )
    )
    conn.execute(text("DROP TABLE base_tbl"))
