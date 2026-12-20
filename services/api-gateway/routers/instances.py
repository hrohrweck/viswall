from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from typing import List
import secrets

from shared.database import get_db
from shared.models import Base, User, Instance
from shared.schemas import (
    InstanceCreate, InstanceUpdate, InstanceResponse,
    InstanceApiKeyResponse,
    UserResponse,
    normalize_agent_status
)
from shared.security import require_auth, require_admin
from shared.audit_logger import log_audit

router = APIRouter()


async def count_instance_dependents(db: AsyncSession, instance_id: int) -> dict[str, int]:
    """Count rows in child tables that reference this instance.

    Metadata-driven: every table with a foreign key to ``instances`` is
    covered, including ones added later. ``audit_logs`` (ON DELETE SET NULL)
    and ``metric_snapshots`` (ON DELETE CASCADE) are excluded because they
    follow the instance on delete instead of blocking it.
    """
    dependents: dict[str, int] = {}
    for table in Base.metadata.tables.values():
        if table.name in ("audit_logs", "metric_snapshots"):
            continue
        instance_fk = next(
            (fk for fk in table.foreign_keys if fk.column.table.name == "instances"),
            None,
        )
        if instance_fk is None:
            continue
        count = await db.scalar(
            select(func.count())
            .select_from(table)
            .where(instance_fk.parent == instance_id)
        )
        if count:
            dependents[table.name] = count
    return dict(sorted(dependents.items()))

@router.get("", response_model=List[InstanceResponse])
async def list_instances(
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """List all instances accessible to the current user"""
    # Get user's accessible instances
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    
    if user.role == "superadmin":
        # Superadmins see all instances
        result = await db.execute(select(Instance))
    else:
        # Others see only their assigned instances
        result = await db.execute(
            select(Instance).where(Instance.id.in_(user.instances or []))
        )
    
    instances = result.scalars().all()
    return [InstanceResponse.model_validate(i) for i in instances]

@router.post("", response_model=InstanceResponse, status_code=status.HTTP_201_CREATED)
async def create_instance(
    data: InstanceCreate,
    user_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Register a new viswall instance"""
    # InstanceCreate.api_key is documented "Generated if not provided": a
    # pre-agreed key (E2E bootstrap, SDK create(api_key=...)) is honored.
    api_key = data.api_key or f"vis_{secrets.token_urlsafe(32)}"
    
    instance = Instance(
        name=data.name,
        hostname=data.hostname,
        api_endpoint=f"https://{data.hostname}/api/v1",  # Default
        api_key=api_key,
        capabilities=data.capabilities,
        status="inactive"  # Will be updated when instance connects
    )
    
    db.add(instance)
    await db.commit()
    # Audit log
    await log_audit(db=db, user_id=user_id, action="create", resource_type="instance", resource_id=instance.id, instance_id=instance.id)

    await db.refresh(instance)
    
    return InstanceResponse.model_validate(instance)

@router.get("/{instance_id}", response_model=InstanceResponse)
async def get_instance(
    instance_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get instance details"""
    # Verify user has access
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    
    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this instance"
        )
    
    result = await db.execute(select(Instance).where(Instance.id == instance_id))
    instance = result.scalar_one_or_none()
    
    if not instance:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Instance not found"
        )
    
    return InstanceResponse.model_validate(instance)

@router.patch("/{instance_id}", response_model=InstanceResponse)
async def update_instance(
    instance_id: int,
    data: InstanceUpdate,
    user_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Update instance configuration"""
    result = await db.execute(select(Instance).where(Instance.id == instance_id))
    instance = result.scalar_one_or_none()
    
    if not instance:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Instance not found"
        )
    
    update_data = data.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(instance, field, value)
    
    await db.commit()
    # Audit log
    await log_audit(db=db, user_id=user_id, action="update", resource_type="instance", resource_id=instance_id, instance_id=instance_id)

    await db.refresh(instance)
    
    return InstanceResponse.model_validate(instance)

@router.delete("/{instance_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_instance(
    instance_id: int,
    user_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Remove an instance from management"""
    result = await db.execute(select(Instance).where(Instance.id == instance_id))
    instance = result.scalar_one_or_none()
    
    if not instance:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Instance not found"
        )

    dependents = await count_instance_dependents(db, instance_id)
    if dependents:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "Instance still has dependent objects. Delete or move them first.",
                "dependents": dependents,
            },
        )

    # Snapshot before the delete; the API key is never logged.
    old_value = {
        "id": instance.id,
        "name": instance.name,
        "hostname": instance.hostname,
        "api_endpoint": instance.api_endpoint,
        "capabilities": instance.capabilities,
        "status": instance.status,
    }

    try:
        await db.delete(instance)
        # log_audit commits, so delete and audit row persist in one
        # transaction. instance_id is omitted because the instance row is
        # gone (and the audit FK would SET NULL anyway).
        await log_audit(db=db, user_id=user_id, action="delete", resource_type="instance", resource_id=str(instance_id), old_value=old_value)
    except IntegrityError:
        # A child row appeared concurrently after the dependent count.
        await db.rollback()
        dependents = await count_instance_dependents(db, instance_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "Instance still has dependent objects. Delete or move them first.",
                "dependents": dependents,
            },
        )


    return None

@router.get("/{instance_id}/api-key", response_model=InstanceApiKeyResponse)
async def reveal_instance_api_key(
    instance_id: int,
    user_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Return the instance API key (admin only) so an agent can enroll.

    The key is generated at creation time and never included in instance
    listings; agents (dns, node, ...) authenticate with it.
    """
    user = await db.scalar(select(User).where(User.id == user_id))
    instance = await db.scalar(select(Instance).where(Instance.id == instance_id))

    if not instance:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Instance not found"
        )

    if user and user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this instance"
        )

    await log_audit(
        db=db,
        user_id=user_id,
        action="reveal_api_key",
        resource_type="instance",
        resource_id=instance_id,
        instance_id=instance_id,
    )

    return {"instance_id": instance_id, "api_key": instance.api_key}

@router.post("/{instance_id}/heartbeat")
async def instance_heartbeat(
    instance_id: int,
    data: dict,
    db: AsyncSession = Depends(get_db)
):
    """Receive heartbeat from an instance (called by instances)"""
    result = await db.execute(
        select(Instance).where(Instance.id == instance_id, Instance.api_key == data.get("api_key"))
    )
    instance = result.scalar_one_or_none()
    
    if not instance:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid instance or API key"
        )
    
    from datetime import datetime
    instance.last_seen = datetime.utcnow()
    instance.status = normalize_agent_status(data.get("status")).value
    
    await db.commit()
    
    # Return any pending configuration changes
    return {"status": "ok", "config_version": instance.config.get("version", 1)}
