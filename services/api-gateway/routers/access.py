"""Shared per-instance access enforcement for routers."""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Instance, User


async def ensure_instance_access(
    db: AsyncSession, instance_id: int, user_id: int
) -> Instance:
    """Load the instance, enforcing the same access rules as instances.py."""
    user = await db.scalar(select(User).where(User.id == user_id))
    if not user:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    instance = await db.scalar(select(Instance).where(Instance.id == instance_id))
    if not instance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Instance not found")

    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to this instance"
        )
    return instance
