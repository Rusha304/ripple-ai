"""Database engine, pragmas and transactions.

pysqlite's implicit transaction handling is disabled so that SQLAlchemy owns
``BEGIN``. Connections opened with ``execution_options(immediate=True)``
start with ``BEGIN IMMEDIATE``, taking SQLite's write lock up front: a writer
either gets the lock or waits up to ``busy_timeout``, instead of failing late
with ``SQLITE_BUSY`` when it first writes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event, insert, select

from ripple.persistence.schema import EXTRA_DDL, SCHEMA_VERSION, meta, metadata

Clock = Callable[[], str]


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def make_engine(path: str | Path, *, echo: bool = False) -> Engine:
    url = "sqlite://" if str(path) == ":memory:" else f"sqlite:///{path}"
    kwargs: dict[str, Any] = {"connect_args": {"check_same_thread": False, "timeout": 10}}
    if str(path) == ":memory:":
        from sqlalchemy.pool import StaticPool

        kwargs["poolclass"] = StaticPool
    engine = create_engine(url, echo=echo, **kwargs)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn: Any, _rec: Any) -> None:
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        if str(path) != ":memory:":
            cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=10000")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.close()

    @event.listens_for(engine, "begin")
    def _on_begin(conn: Connection) -> None:
        if conn.get_execution_options().get("immediate"):
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            conn.exec_driver_sql("BEGIN")

    return engine


def init_db(engine: Engine) -> None:
    metadata.create_all(engine)
    with engine.begin() as conn:
        for ddl in EXTRA_DDL:
            conn.exec_driver_sql(ddl)
        row = conn.execute(select(meta.c.value).where(meta.c.key == "schema_version")).first()
        if row is None:
            conn.execute(insert(meta).values(key="schema_version", value=str(SCHEMA_VERSION)))
        elif int(row[0]) != SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema {row[0]} does not match application schema {SCHEMA_VERSION}"
            )


@contextmanager
def write_tx(engine: Engine) -> Iterator[Connection]:
    """A short write transaction holding SQLite's reserved lock from the start."""
    with engine.connect().execution_options(immediate=True) as conn, conn.begin():
        yield conn


@contextmanager
def read_tx(engine: Engine) -> Iterator[Connection]:
    """A read transaction: one consistent WAL snapshot for every query inside it."""
    with engine.connect() as conn, conn.begin():
        yield conn
