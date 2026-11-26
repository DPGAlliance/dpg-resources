"""LangGraph checkpointers (workflow state persistence). All are open source.

memory:   in-process, lost on restart. Tests and throwaway runs.
sqlite:   single file. Local development, single instance.
postgres: shared database. Survives restarts, multiple app instances.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

CheckpointerKind = Literal["memory", "sqlite", "postgres"]


@asynccontextmanager
async def open_checkpointer(
    kind: CheckpointerKind,
    *,
    sqlite_path: Path | None = None,
    postgres_url: str | None = None,
) -> AsyncIterator[BaseCheckpointSaver]:
    if kind == "memory":
        yield InMemorySaver()
    elif kind == "sqlite":
        if sqlite_path is None:
            raise ValueError("CHECKPOINTER=sqlite requires SQLITE_PATH")
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(sqlite_path)) as saver:
            yield saver
    elif kind == "postgres":
        if not postgres_url:
            raise ValueError("CHECKPOINTER=postgres requires POSTGRES_URL")
        # A pool (rather than one connection) reconnects if the database
        # restarts. Connection settings are the ones the saver requires.
        async with AsyncConnectionPool(
            postgres_url,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            check=AsyncConnectionPool.check_connection,
            open=False,
        ) as pool:
            saver = AsyncPostgresSaver(pool)
            await saver.setup()
            yield saver
    else:
        raise ValueError(f"unknown checkpointer: {kind!r}")
