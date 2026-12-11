from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import AsyncConnection, conninfo
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

from app.core.config import get_settings


@asynccontextmanager
async def open_agent_checkpointer():
    settings = get_settings()
    database_url = make_url(settings.database_url)
    if database_url.drivername != "postgresql+asyncpg":
        raise ValueError("LangGraph Postgres checkpointing requires a PostgreSQL database URL")

    connection_info: dict[str, Any] = {
        "host": database_url.host,
        "port": database_url.port,
        "dbname": database_url.database,
        "user": database_url.username,
        "password": database_url.password,
        "options": f"-csearch_path={settings.database_schema},public",
        "application_name": "vitaagent-agent-checkpointer",
    }
    connection_string = conninfo.make_conninfo(**connection_info)
    async with await AsyncConnection.connect(
        connection_string,
        autocommit=True,
        row_factory=dict_row,
    ) as connection:
        checkpointer = AsyncPostgresSaver(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=None))
        await checkpointer.setup()
        yield checkpointer
