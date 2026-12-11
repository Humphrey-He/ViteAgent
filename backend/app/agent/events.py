from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import AgentRun, RunEvent

RunEventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


def create_run_event_callback(
    session_factory: async_sessionmaker[AsyncSession], run_id: UUID,
) -> RunEventCallback:
    async def emit(name: str, data: dict[str, Any]) -> None:
        async with session_factory() as session:
            status = await session.scalar(select(AgentRun.status).where(AgentRun.id == run_id))
            if status is None or status in {"COMPLETED", "FAILED", "CANCELLED"}:
                return
            sequence = int(await session.scalar(
                select(func.coalesce(func.max(RunEvent.sequence), 0)).where(RunEvent.run_id == run_id)
            ))
            session.add(RunEvent(run_id=run_id, sequence=sequence + 1, name=name, data=data))
            await session.commit()

    return emit
