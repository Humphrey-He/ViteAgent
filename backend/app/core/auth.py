from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session
from app.models import User


async def get_current_user(session: AsyncSession = Depends(get_session)) -> User:
    settings = get_settings()
    if settings.app_env not in {"local", "test"}:
        raise HTTPException(status_code=401, detail="authentication provider is not configured")

    auth_subject = "local-demo-user"
    await session.execute(
        insert(User)
        .values(auth_subject=auth_subject)
        .on_conflict_do_nothing(index_elements=[User.auth_subject])
    )
    await session.commit()
    user = await session.scalar(select(User).where(User.auth_subject == auth_subject))
    if user is None:
        raise RuntimeError("local development user could not be loaded")
    return user
