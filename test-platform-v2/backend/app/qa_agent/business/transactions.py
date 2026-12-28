"""Keep SQLite SAVEPOINTs inside an actual transaction owned by the caller."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session


@contextmanager
def write_savepoint(db: Session) -> Iterator[None]:
    """Enter a short database-only block, without committing the caller's work."""
    conn = db.connection()
    driver = conn.connection.driver_connection
    if conn.dialect.name == "sqlite" and driver is not None and not driver.in_transaction:
        # Under legacy sqlite3, SAVEPOINT before any DML starts its own transaction.
        # Its RELEASE would commit independently. Take the write slot before any
        # reads in this block so a concurrent commit cannot invalidate its snapshot.
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    with db.begin_nested():
        yield
