from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_
from sqlalchemy.exc import IntegrityError
from typing import List, Optional
from datetime import datetime
import logging

from shared.database import get_db
from shared.models import MailAlias, MailDomain, MailUser, User, MailMessage
from shared.schemas import (
    MailDomainCreate, MailDomainUpdate, MailDomainResponse,
    MailUserCreate, MailUserUpdate, MailUserResponse,
    MailAliasCreate, MailAliasUpdate, MailAliasResponse,
    MailMessageCreate, MailMessageResponse,
    MailClassificationResult,
    MailMessageListParams, MailMessageActionRequest,
    MailLogsPage,
    MailDnsRecordSpec, MailDnsRecordsResponse,
    MailDnsCheckResponse,
    LLMConfig
)
from shared.security import require_auth, require_admin, get_password_hash
from shared.audit_logger import log_audit
from utils.agent_client import agent_request, AgentClientError, log_agent_dispatch
from utils.dkim import generate_dkim_keypair
from utils.dns_check import run_dns_check
from mail_classifier import (
    classify_email,
    LLMClassificationError,
    DEFAULT_CATEGORIES,
)
from .access import ensure_instance_access

logger = logging.getLogger(__name__)

router = APIRouter()

MAIL_AGENT_SERVICE = "mail"
# ============================================================================
# MAIL DOMAIN ENDPOINTS
# ============================================================================

@router.get("/domains/{instance_id}", response_model=List[MailDomainResponse])
async def get_domains(
    instance_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get all mail domains for an instance"""
    # Verify user has access to this instance
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    
    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(status_code=403, detail="Access denied to this instance")
    
    result = await db.execute(
        select(MailDomain).where(MailDomain.instance_id == instance_id)
    )
    domains = result.scalars().all()
    return [MailDomainResponse.model_validate(d) for d in domains]

@router.post("/domains/{instance_id}", response_model=MailDomainResponse, status_code=status.HTTP_201_CREATED)
async def create_domain(
    instance_id: int,
    data: MailDomainCreate,
    background_tasks: BackgroundTasks,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Create a new mail domain with optional DKIM generation"""
    
    await ensure_instance_access(db, instance_id, admin_id)
    
    # Check for duplicate domain
    result = await db.execute(
        select(MailDomain).where(
            and_(
                MailDomain.instance_id == instance_id,
                MailDomain.domain == data.domain
            )
        )
    )
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Domain already exists on this instance")
    
    # Inject default categories if LLM is enabled but no categories provided
    llm_config = data.llm_config or {}
    if data.llm_enabled and not llm_config.get("categories"):
        llm_config["categories"] = DEFAULT_CATEGORIES

    domain = MailDomain(
        instance_id=instance_id,
        domain=data.domain,
        enabled=data.enabled,
        spam_filter_enabled=data.spam_filter_enabled,
        virus_scan_enabled=data.virus_scan_enabled,
        dkim_enabled=data.dkim_enabled,
        dmarc_enabled=data.dmarc_enabled,
        spf_enabled=data.spf_enabled,
        llm_enabled=data.llm_enabled,
        llm_config=llm_config,
        mta_forward_enabled=data.mta_forward_enabled,
        mta_forward_host=data.mta_forward_host,
        mta_forward_port=data.mta_forward_port,
    )
    
    db.add(domain)
    await db.commit()
    # Audit log
    await log_audit(db=db, user_id=admin_id, action="create", resource_type="mail_domain", resource_id=domain.id, instance_id=instance_id)

    await db.refresh(domain)
    
    # Generate and persist DKIM key material inline when enabled; the
    # background reload below re-installs it on the mail agent.
    if data.dkim_enabled:
        selector, public_key_b64, private_key_pem = generate_dkim_keypair()
        domain.dkim_selector = selector
        domain.dkim_public_key = public_key_b64
        domain.dkim_private_key = private_key_pem
        await db.commit()
        await db.refresh(domain)
    
    # Trigger Exim config reload on instance
    background_tasks.add_task(reload_mail_config, instance_id)
    
    return MailDomainResponse.model_validate(domain)

@router.get("/domains/detail/{domain_id}", response_model=MailDomainResponse)
async def get_domain(
    domain_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get mail domain details"""
    result = await db.execute(
        select(MailDomain, MailDomain.instance_id).where(MailDomain.id == domain_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    domain, instance_id = row
    
    # Verify access
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(status_code=403, detail="Access denied")
    
    return MailDomainResponse.model_validate(domain)

@router.patch("/domains/{domain_id}", response_model=MailDomainResponse)
async def update_domain(
    domain_id: int,
    data: MailDomainUpdate,
    background_tasks: BackgroundTasks,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Update mail domain settings"""
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()
    
    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    await ensure_instance_access(db, domain.instance_id, admin_id)
    
    update_data = data.model_dump(exclude_unset=True)
    
    # Handle LLM config specially
    if "llm_config" in update_data:
        domain.llm_config.update(update_data.pop("llm_config"))
    
    for field, value in update_data.items():
        setattr(domain, field, value)

    if domain.mta_forward_enabled and not domain.mta_forward_host:
        raise HTTPException(status_code=422, detail="mta_forward_host is required when MTA forwarding is enabled")

    domain.updated_at = datetime.utcnow()
    await db.commit()
    # Audit log
    await log_audit(db=db, user_id=admin_id, action="update", resource_type="mail_domain", resource_id=domain_id, instance_id=domain.instance_id)

    await db.refresh(domain)
    
    # Reload mail config
    background_tasks.add_task(reload_mail_config, domain.instance_id)
    
    return MailDomainResponse.model_validate(domain)

@router.delete("/domains/{domain_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_domain(
    domain_id: int,
    background_tasks: BackgroundTasks,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Delete a mail domain and all its users"""
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()
    
    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    await ensure_instance_access(db, domain.instance_id, admin_id)
    
    instance_id = domain.instance_id
    
    try:
        await db.delete(domain)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=500, detail="Failed to delete mail domain")
    # Audit log
    await log_audit(db=db, user_id=admin_id, action="delete", resource_type="mail_domain", resource_id=domain_id, instance_id=instance_id)

    
    # Reload mail config
    background_tasks.add_task(reload_mail_config, instance_id)
    
    return None

@router.post("/domains/{domain_id}/dkim/regenerate")
async def regenerate_dkim(
    domain_id: int,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Regenerate DKIM keys for a domain and install them on the mail agent"""
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()
    
    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    await ensure_instance_access(db, domain.instance_id, admin_id)
    
    if not domain.dkim_enabled:
        raise HTTPException(status_code=400, detail="DKIM is not enabled for this domain")
    
    selector, public_key_b64, private_key_pem = generate_dkim_keypair()
    domain.dkim_selector = selector
    domain.dkim_public_key = public_key_b64
    domain.dkim_private_key = private_key_pem
    await db.commit()
    await db.refresh(domain)
    
    installed = False
    try:
        await agent_request(
            db=db,
            instance_id=domain.instance_id,
            method="POST",
            path="/dkim/install",
            json_data={
                "domain": domain.domain,
                "selector": selector,
                "private_key_pem": private_key_pem,
            },
            service=MAIL_AGENT_SERVICE,
            timeout=10.0,
        )
        installed = True
        await log_agent_dispatch(
            db,
            instance_id=domain.instance_id,
            resource_type="mail_agent",
            action="deploy",
            path="/dkim/install",
            ok=True,
            detail=f"DKIM key installed for {domain.domain}",
            user_id=admin_id,
        )
    except AgentClientError as e:
        logger.error(f"Failed to install DKIM key for {domain.domain} on instance {domain.instance_id}: {e}")
        await log_agent_dispatch(
            db,
            instance_id=domain.instance_id,
            resource_type="mail_agent",
            action="deploy",
            path="/dkim/install",
            ok=False,
            detail=f"DKIM install for {domain.domain} failed: {e}",
            user_id=admin_id,
        )
    
    await log_audit(
        db=db,
        user_id=admin_id,
        action="update",
        resource_type="mail_domain",
        resource_id=str(domain_id),
        instance_id=domain.instance_id,
        new_value={"dkim_selector": selector, "installed": installed},
    )
    
    return {
        "status": "ok",
        "installed": installed,
        "dns_name": f"{selector}._domainkey.{domain.domain}",
        "dns_value": f"v=DKIM1; k=rsa; p={public_key_b64}",
    }

@router.get("/domains/{domain_id}/dns-records", response_model=MailDnsRecordsResponse)
async def get_dns_records(
    domain_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get the DNS records a mail domain needs published (MX, SPF, DKIM, DMARC)."""
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()

    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")

    await ensure_instance_access(db, domain.instance_id, user_id)

    records: List[MailDnsRecordSpec] = [
        MailDnsRecordSpec(
            key="mx",
            type="MX",
            name=domain.domain,
            value=f"10 mail.{domain.domain}.",
            note=f"Also create an A/AAAA record for mail.{domain.domain} pointing at this appliance.",
        )
    ]

    if domain.spf_enabled:
        records.append(MailDnsRecordSpec(
            key="spf",
            type="TXT",
            name=domain.domain,
            value=f"v=spf1 mx a:mail.{domain.domain} ~all",
        ))

    if domain.dkim_enabled:
        dkim_value: Optional[str] = None
        dkim_note: Optional[str] = None
        if domain.dkim_public_key:
            dkim_value = f"v=DKIM1; k=rsa; p={domain.dkim_public_key}"
        else:
            dkim_note = "not_generated"

        records.append(MailDnsRecordSpec(
            key="dkim",
            type="TXT",
            name=f"{domain.dkim_selector}._domainkey.{domain.domain}",
            value=dkim_value,
            note=dkim_note,
        ))

    if domain.dmarc_enabled:
        records.append(MailDnsRecordSpec(
            key="dmarc",
            type="TXT",
            name=f"_dmarc.{domain.domain}",
            value=f"v=DMARC1; p=quarantine; rua=mailto:dmarc@{domain.domain}",
        ))

    return MailDnsRecordsResponse(domain=domain.domain, records=records)

@router.post("/domains/{domain_id}/dns-check", response_model=MailDnsCheckResponse)
async def check_domain_dns(
    domain_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Run a live DNS check of the records a mail domain needs published."""
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()

    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")

    await ensure_instance_access(db, domain.instance_id, user_id)

    return await run_dns_check(db, domain)

# ============================================================================
# MAIL USER ENDPOINTS
# ============================================================================

@router.get("/users/{domain_id}", response_model=List[MailUserResponse])
async def get_users(
    domain_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get all mail users for a domain"""
    # Verify domain access
    result = await db.execute(
        select(MailDomain.instance_id).where(MailDomain.id == domain_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    instance_id = row[0]
    
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(status_code=403, detail="Access denied")
    
    result = await db.execute(
        select(MailUser).where(MailUser.domain_id == domain_id)
    )
    users = result.scalars().all()
    return [MailUserResponse.model_validate(u) for u in users]

@router.post("/users/{domain_id}", response_model=MailUserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    domain_id: int,
    data: MailUserCreate,
    background_tasks: BackgroundTasks,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Create a new mail user"""
    # Verify domain exists
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()
    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    await ensure_instance_access(db, domain.instance_id, admin_id)
    
    # Check for duplicate username
    result = await db.execute(
        select(MailUser).where(
            and_(
                MailUser.domain_id == domain_id,
                MailUser.username == data.username
            )
        )
    )
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=400, 
            detail=f"User {data.username} already exists in this domain"
        )
    
    # Hash password if provided
    password_hash = None
    if data.password:
        password_hash = get_password_hash(data.password)
    
    user = MailUser(
        domain_id=domain_id,
        username=data.username,
        password_hash=password_hash,
        full_name=data.full_name,
        quota_bytes=data.quota_bytes,
        enabled=data.enabled,
        forward_to=data.forward_to,
        vacation_enabled=False
    )
    
    db.add(user)
    await db.commit()
    await log_audit(
        db=db,
        user_id=admin_id,
        action="create",
        resource_type="mail_user",
        resource_id=str(user.id),
        instance_id=domain.instance_id,
        new_value={"username": user.username},
    )
    await db.refresh(user)
    
    # Create maildir
    background_tasks.add_task(create_maildir, domain.domain, data.username)
    
    return MailUserResponse.model_validate(user)

@router.get("/users/detail/{user_id}", response_model=MailUserResponse)
async def get_user(
    user_id: int,
    auth_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get mail user details"""
    result = await db.execute(
        select(MailUser, MailDomain.instance_id)
        .join(MailDomain)
        .where(MailUser.id == user_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    
    user, instance_id = row
    
    # Verify access
    result = await db.execute(select(User).where(User.id == auth_id))
    auth_user = result.scalar_one()
    if auth_user.role != "superadmin" and instance_id not in (auth_user.instances or []):
        raise HTTPException(status_code=403, detail="Access denied")
    
    return MailUserResponse.model_validate(user)

@router.patch("/users/{user_id}", response_model=MailUserResponse)
async def update_user(
    user_id: int,
    data: MailUserUpdate,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Update mail user settings"""
    result = await db.execute(
        select(MailUser).where(MailUser.id == user_id)
    )
    user = result.scalar_one_or_none()
    
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == user.domain_id)
    )
    domain = result.scalar_one_or_none()

    await ensure_instance_access(db, domain.instance_id if domain else None, admin_id)

    old_audit = {
        "username": user.username,
        "full_name": user.full_name,
        "quota_bytes": user.quota_bytes,
        "enabled": user.enabled,
    }

    update_data = data.model_dump(exclude_unset=True)
    
    # Handle password specially
    password_changed = False
    if "password" in update_data:
        password = update_data.pop("password")
        if password:
            user.password_hash = get_password_hash(password)
            password_changed = True
    
    for field, value in update_data.items():
        setattr(user, field, value)
    
    new_audit = {
        "username": user.username,
        "full_name": user.full_name,
        "quota_bytes": user.quota_bytes,
        "enabled": user.enabled,
    }
    if password_changed:
        new_audit["password_changed"] = True

    user.updated_at = datetime.utcnow()
    await db.commit()
    await log_audit(
        db=db,
        user_id=admin_id,
        action="update",
        resource_type="mail_user",
        resource_id=str(user.id),
        instance_id=domain.instance_id if domain else None,
        old_value=old_audit,
        new_value=new_audit,
    )
    await db.refresh(user)
    
    return MailUserResponse.model_validate(user)

@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Delete a mail user"""
    result = await db.execute(
        select(MailUser).where(MailUser.id == user_id)
    )
    user = result.scalar_one_or_none()
    
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == user.domain_id)
    )
    domain = result.scalar_one_or_none()

    await ensure_instance_access(db, domain.instance_id if domain else None, admin_id)

    await db.delete(user)
    # Audit row written in the same transaction as the delete: log_audit
    # commits, so the delete and the audit entry persist together or not
    # at all.
    await log_audit(
        db=db,
        user_id=admin_id,
        action="delete",
        resource_type="mail_user",
        resource_id=str(user.id),
        instance_id=domain.instance_id,
        old_value={"username": user.username},
    )
    
    return None

# ============================================================================
# MAIL ALIAS ENDPOINTS
# ============================================================================

@router.get("/aliases/{domain_id}", response_model=List[MailAliasResponse])
async def get_aliases(
    domain_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get all mail aliases for a domain"""
    # Verify domain access
    result = await db.execute(
        select(MailDomain.instance_id).where(MailDomain.id == domain_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    instance_id = row[0]
    
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(status_code=403, detail="Access denied")
    
    result = await db.execute(
        select(MailAlias).where(MailAlias.domain_id == domain_id)
    )
    aliases = result.scalars().all()
    return [MailAliasResponse.model_validate(a) for a in aliases]

@router.post("/aliases/{domain_id}", response_model=MailAliasResponse, status_code=status.HTTP_201_CREATED)
async def create_alias(
    domain_id: int,
    data: MailAliasCreate,
    background_tasks: BackgroundTasks,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Create a new mail alias"""
    # Verify domain exists
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()
    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")
    
    await ensure_instance_access(db, domain.instance_id, admin_id)
    
    # Check for duplicate alias
    result = await db.execute(
        select(MailAlias).where(
            and_(
                MailAlias.domain_id == domain_id,
                MailAlias.source == data.source,
                MailAlias.destination == data.destination
            )
        )
    )
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Alias already exists")
    
    alias = MailAlias(
        domain_id=domain_id,
        source=data.source,
        destination=data.destination,
        enabled=data.enabled
    )
    
    db.add(alias)
    await db.commit()
    # Audit log
    await log_audit(db=db, user_id=admin_id, action="create", resource_type="mail_alias", resource_id=alias.id, instance_id=domain.instance_id)

    await db.refresh(alias)
    
    # Trigger Exim config reload on instance
    background_tasks.add_task(reload_mail_config, domain.instance_id)
    
    return MailAliasResponse.model_validate(alias)

@router.patch("/aliases/{alias_id}", response_model=MailAliasResponse)
async def update_alias(
    alias_id: int,
    data: MailAliasUpdate,
    background_tasks: BackgroundTasks,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Update a mail alias"""
    result = await db.execute(
        select(MailAlias, MailDomain.instance_id)
        .join(MailDomain)
        .where(MailAlias.id == alias_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Alias not found")
    
    alias, instance_id = row
    
    await ensure_instance_access(db, instance_id, admin_id)
    
    update_data = data.model_dump(exclude_unset=True)
    
    # Check for duplicate alias if source or destination changed
    if "source" in update_data or "destination" in update_data:
        new_source = update_data.get("source", alias.source)
        new_destination = update_data.get("destination", alias.destination)
        result = await db.execute(
            select(MailAlias).where(
                and_(
                    MailAlias.domain_id == alias.domain_id,
                    MailAlias.source == new_source,
                    MailAlias.destination == new_destination,
                    MailAlias.id != alias_id
                )
            )
        )
        if result.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Alias already exists")
    
    for field, value in update_data.items():
        setattr(alias, field, value)
    
    alias.updated_at = datetime.utcnow()
    await db.commit()
    # Audit log
    await log_audit(db=db, user_id=admin_id, action="update", resource_type="mail_alias", resource_id=alias_id, instance_id=instance_id)

    await db.refresh(alias)
    
    # Reload mail config
    background_tasks.add_task(reload_mail_config, instance_id)
    
    return MailAliasResponse.model_validate(alias)

@router.delete("/aliases/{alias_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_alias(
    alias_id: int,
    background_tasks: BackgroundTasks,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Delete a mail alias"""
    result = await db.execute(
        select(MailAlias, MailDomain.instance_id)
        .join(MailDomain)
        .where(MailAlias.id == alias_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Alias not found")
    
    alias, instance_id = row
    
    await ensure_instance_access(db, instance_id, admin_id)
    
    await db.delete(alias)
    await db.commit()
    # Audit log
    await log_audit(db=db, user_id=admin_id, action="delete", resource_type="mail_alias", resource_id=alias_id, instance_id=instance_id)

    
    # Reload mail config
    background_tasks.add_task(reload_mail_config, instance_id)
    
    return None

# ============================================================================
# MAIL QUEUE AND STATUS ENDPOINTS
# ============================================================================

@router.get("/queue/{instance_id}")
async def get_mail_queue(
    instance_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get current mail queue status for an instance"""
    await ensure_instance_access(db, instance_id, user_id)
    # This would fetch from the mail service agent
    return {
        "instance_id": instance_id,
        "queue_size": 0,
        "deferred": 0,
        "frozen": 0,
        "recent_activity": []
    }

@router.post("/queue/{instance_id}/flush")
async def flush_mail_queue(
    instance_id: int,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Force immediate delivery attempt for queued messages"""
    await ensure_instance_access(db, instance_id, admin_id)
    return {"status": "queued", "action": "flush_queue"}

@router.get("/stats/{instance_id}")
async def get_mail_stats(
    instance_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db)
):
    """Get comprehensive mail statistics"""
    await ensure_instance_access(db, instance_id, user_id)
    return {
        "instance_id": instance_id,
        "domains": 0,
        "users": 0,
        "messages_today": 0,
        "spam_blocked": 0,
        "viruses_blocked": 0,
        "queue_size": 0,
        "storage_used": 0
    }

@router.get("/logs/{instance_id}", response_model=MailLogsPage)
async def get_mail_logs(
    instance_id: int,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200),
    q: Optional[str] = None,
    domain: Optional[str] = None,
    mail_id: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    """Get one page of exim mainlog lines from an instance's mail agent.

    Read scope matches GET /domains/{instance_id} (superadmin or instance
    membership). The agent also reports a diagnostic source_files field
    that MailLogsPage intentionally drops (pydantic strips extras).
    """
    await ensure_instance_access(db, instance_id, user_id)

    if limit > 500:
        limit = 500
    elif limit < 1:
        limit = 1

    params = {"offset": offset, "limit": limit}
    for name, value in (
        ("q", q), ("domain", domain), ("mail_id", mail_id),
        ("since", since), ("until", until),
    ):
        if value is not None:
            params[name] = value

    try:
        page = await agent_request(
            db=db,
            instance_id=instance_id,
            method="GET",
            path="/logs",
            params=params,
            service=MAIL_AGENT_SERVICE,
            timeout=15.0,
        )
    except AgentClientError:
        raise HTTPException(status_code=502, detail="mail agent unreachable or logs endpoint unavailable")
    return page

# ============================================================================
# LLM CLASSIFICATION ENDPOINTS
# ============================================================================

@router.post("/domains/{domain_id}/classify")
async def test_classify_email(
    domain_id: int,
    test_data: dict,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Test LLM classification on a sample email"""
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == domain_id)
    )
    domain = result.scalar_one_or_none()

    if not domain:
        raise HTTPException(status_code=404, detail="Domain not found")

    await ensure_instance_access(db, domain.instance_id, admin_id)

    if not domain.llm_enabled:
        raise HTTPException(status_code=400, detail="LLM not enabled for this domain")

    try:
        classification = await classify_email(
            db=db,
            subject=test_data.get("subject", "Test email"),
            sender=test_data.get("sender", "test@example.com"),
            body_preview=test_data.get("body_preview"),
        )
        return classification
    except LLMClassificationError as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.post("/classify-inbound")
async def classify_inbound_email(
    data: MailMessageCreate,
    db: AsyncSession = Depends(get_db),
    user_id: int = Depends(require_admin),
):
    """Internal endpoint for mail agent to classify incoming email"""
    # Verify domain exists and LLM is enabled
    result = await db.execute(
        select(MailDomain).where(MailDomain.id == data.domain_id)
    )
    domain = result.scalar_one_or_none()

    # shortcut: gate 404s a missing domain here; only llm-disabled still stores as pending
    await ensure_instance_access(
        db, domain.instance_id if domain else None, user_id
    )

    if not domain or not domain.llm_enabled:
        # Store message without classification
        message = MailMessage(
            domain_id=data.domain_id,
            message_id=data.message_id,
            sender=data.sender,
            recipients=data.recipients,
            subject=data.subject,
            size_bytes=data.size_bytes,
            body_preview=data.body_preview,
            status="pending",
        )
        db.add(message)
        await db.commit()
        return {"classified": False, "reason": "LLM not enabled"}

    try:
        classification = await classify_email(
            db=db,
            subject=data.subject or "",
            sender=data.sender,
            body_preview=data.body_preview,
        )
    except LLMClassificationError as e:
        # Store message with classification error
        message = MailMessage(
            domain_id=data.domain_id,
            message_id=data.message_id,
            sender=data.sender,
            recipients=data.recipients,
            subject=data.subject,
            size_bytes=data.size_bytes,
            body_preview=data.body_preview,
            status="pending",
        )
        db.add(message)
        await db.commit()
        return {"classified": False, "reason": str(e)}

    # Store classified message
    message = MailMessage(
        domain_id=data.domain_id,
        message_id=data.message_id,
        sender=data.sender,
        recipients=data.recipients,
        subject=data.subject,
        size_bytes=data.size_bytes,
        body_preview=data.body_preview,
        llm_category=classification["category"],
        llm_confidence=classification["confidence"],
        llm_reason=classification["reason"],
        llm_provider=classification["provider"],
        llm_model=classification["model"],
        classified_at=datetime.utcnow(),
        action_taken=classification["default_action"],
        status="classified",
    )
    db.add(message)
    await db.commit()

    return {
        "classified": True,
        "category": classification["category"],
        "confidence": classification["confidence"],
        "action": classification["default_action"],
        "reason": classification["reason"],
    }


@router.get("/messages/{domain_id}", response_model=List[MailMessageResponse])
async def list_mail_messages(
    domain_id: int,
    category: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    """List classified emails for a domain with optional filters"""
    # Verify access
    result = await db.execute(
        select(MailDomain.instance_id).where(MailDomain.id == domain_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Domain not found")

    instance_id = row[0]
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(status_code=403, detail="Access denied")

    # Build query
    query = select(MailMessage).where(MailMessage.domain_id == domain_id)

    if category:
        query = query.where(MailMessage.llm_category == category)
    if status:
        query = query.where(MailMessage.status == status)

    query = query.order_by(MailMessage.received_at.desc()).limit(limit).offset(offset)

    result = await db.execute(query)
    messages = result.scalars().all()
    return [MailMessageResponse.model_validate(m) for m in messages]


@router.get("/messages/detail/{message_id}", response_model=MailMessageResponse)
async def get_mail_message(
    message_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    """Get detailed information about a classified email"""
    result = await db.execute(
        select(MailMessage, MailDomain.instance_id)
        .join(MailDomain)
        .where(MailMessage.id == message_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Message not found")

    message, instance_id = row

    # Verify access
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    if user.role != "superadmin" and instance_id not in (user.instances or []):
        raise HTTPException(status_code=403, detail="Access denied")

    return MailMessageResponse.model_validate(message)


@router.post("/messages/{message_id}/reclassify")
async def reclassify_message(
    message_id: int,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Retry LLM classification for an existing message"""
    result = await db.execute(
        select(MailMessage, MailDomain)
        .join(MailDomain)
        .where(MailMessage.id == message_id)
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Message not found")

    message, domain = row

    await ensure_instance_access(db, domain.instance_id, admin_id)

    if not domain.llm_enabled:
        raise HTTPException(status_code=400, detail="LLM not enabled for this domain")

    try:
        classification = await classify_email(
            db=db,
            subject=message.subject or "",
            sender=message.sender,
            body_preview=message.body_preview,
        )
    except LLMClassificationError as e:
        raise HTTPException(status_code=502, detail=str(e))

    # Update message
    message.llm_category = classification["category"]
    message.llm_confidence = classification["confidence"]
    message.llm_reason = classification["reason"]
    message.llm_provider = classification["provider"]
    message.llm_model = classification["model"]
    message.classified_at = datetime.utcnow()
    message.action_taken = classification["default_action"]
    message.status = "classified"

    await db.commit()
    await db.refresh(message)

    return MailMessageResponse.model_validate(message)


@router.post("/messages/{message_id}/action")
async def message_action(
    message_id: int,
    action_data: MailMessageActionRequest,
    admin_id: int = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Take admin action on a classified message (deliver, quarantine, reject)"""
    result = await db.execute(
        select(MailMessage).where(MailMessage.id == message_id)
    )
    message = result.scalar_one_or_none()

    if not message:
        raise HTTPException(status_code=404, detail="Message not found")

    instance_id = await db.scalar(
        select(MailDomain.instance_id).where(MailDomain.id == message.domain_id)
    )
    await ensure_instance_access(db, instance_id, admin_id)

    message.action_taken = action_data.action
    message.action_reason = action_data.reason
    message.action_taken_at = datetime.utcnow()
    message.action_taken_by = admin_id
    message.status = action_data.action

    await db.commit()
    await db.refresh(message)

    return MailMessageResponse.model_validate(message)

# ============================================================================
# BACKGROUND TASKS (These would be actual async tasks in production)
# ============================================================================

async def reload_mail_config(instance_id: int):
    """Re-install persisted DKIM keys, then reload Exim config on an instance"""
    from shared.database import AsyncSessionLocal
    import logging
    logger = logging.getLogger(__name__)

    async with AsyncSessionLocal() as db:
        # Re-push persisted keys so restarts/redeploys converge before the reload.
        result = await db.execute(
            select(MailDomain).where(
                MailDomain.instance_id == instance_id,
                MailDomain.dkim_enabled.is_(True),
                MailDomain.dkim_private_key.isnot(None),
            )
        )
        for domain in result.scalars().all():
            try:
                await agent_request(
                    db=db,
                    instance_id=instance_id,
                    method="POST",
                    path="/dkim/install",
                    json_data={
                        "domain": domain.domain,
                        "selector": domain.dkim_selector,
                        "private_key_pem": domain.dkim_private_key,
                    },
                    service=MAIL_AGENT_SERVICE,
                    timeout=10.0,
                )
                await log_agent_dispatch(
                    db, instance_id=instance_id, resource_type="mail_agent",
                    action="deploy", path="/dkim/install", ok=True,
                    detail=f"DKIM key re-installed for {domain.domain}",
                )
            except AgentClientError as e:
                logger.error(f"Failed to re-install DKIM key for {domain.domain} on instance {instance_id}: {e}")
                await log_agent_dispatch(
                    db, instance_id=instance_id, resource_type="mail_agent",
                    action="deploy", path="/dkim/install", ok=False,
                    detail=f"DKIM re-install for {domain.domain} failed: {e}",
                )
        try:
            await agent_request(
                db=db,
                instance_id=instance_id,
                method="POST",
                path="/reload",
                service=MAIL_AGENT_SERVICE,
            )
            await log_agent_dispatch(
                db, instance_id=instance_id, resource_type="mail_agent",
                action="deploy", path="/reload", ok=True,
                detail="Mail (Exim) configuration reloaded",
            )
        except AgentClientError as e:
            logger.error(f"Failed to reload mail config on instance {instance_id}: {e}")
            await log_agent_dispatch(
                db, instance_id=instance_id, resource_type="mail_agent",
                action="deploy", path="/reload", ok=False,
                detail=f"Mail config reload failed: {e}",
            )

async def create_maildir(domain: str, username: str):
    """Create Maildir for a new user"""
    import logging
    logger = logging.getLogger(__name__)
    logger.info(f"Maildir creation requested for {username}@{domain} (agent endpoint not yet implemented)")
