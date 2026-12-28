import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_
from typing import List, Dict, Any
from datetime import datetime

from shared.database import get_db
from shared.models import (
    MetricSnapshot,
    FirewallRule,
    MailDomain,
    VPNServer,
    Instance,
    User,
)
from shared.schemas import (
    MetricSnapshotResponse,
    MetricsQuery,
    MetricsSummary,
)
from shared.security import require_auth

from metrics_collector import REDIS_URL
from .access import ensure_instance_access

router = APIRouter()


@router.get("/latest/{instance_id}", response_model=MetricSnapshotResponse)
async def get_latest_metrics(
    instance_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    """Get latest metrics snapshot for an instance"""
    await ensure_instance_access(db, instance_id, user_id)
    result = await db.execute(
        select(MetricSnapshot)
        .where(MetricSnapshot.instance_id == instance_id)
        .order_by(MetricSnapshot.timestamp.desc())
        .limit(1)
    )
    snapshot = result.scalar_one_or_none()

    if not snapshot:
        # Return a placeholder snapshot if no metrics collected yet
        return MetricSnapshotResponse(
            id=0,
            instance_id=instance_id,
            timestamp=datetime.utcnow(),
        )

    return MetricSnapshotResponse.model_validate(snapshot)


@router.post("/query", response_model=List[MetricSnapshotResponse])
async def query_metrics(
    query: MetricsQuery,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    """Query historical metrics snapshots"""
    instance_ids = query.instance_ids
    if not instance_ids:
        instance_ids = [r[0] for r in (await db.execute(select(Instance.id))).all()]
    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None or (
        user.role != "superadmin"
        and set(instance_ids) - set(user.instances or [])
    ):
        raise HTTPException(status_code=403, detail="Access denied to this instance")

    stmt = select(MetricSnapshot)

    if query.instance_ids:
        stmt = stmt.where(MetricSnapshot.instance_id.in_(query.instance_ids))

    if query.start_time:
        stmt = stmt.where(MetricSnapshot.timestamp >= query.start_time)

    if query.end_time:
        stmt = stmt.where(MetricSnapshot.timestamp <= query.end_time)

    # Bounded response: newest snapshots win, the cap guards memory/serialization
    stmt = stmt.order_by(MetricSnapshot.timestamp.desc()).limit(50_000)

    result = await db.execute(stmt)
    snapshots = result.scalars().all()

    return [MetricSnapshotResponse.model_validate(s) for s in snapshots]


@router.post("/summary", response_model=List[MetricsSummary])
async def get_metrics_summary(
    query: MetricsQuery,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    """Get aggregated metrics summary per instance"""
    instance_ids = query.instance_ids or []

    if not instance_ids:
        # Get all instances if none specified
        result = await db.execute(select(Instance.id))
        instance_ids = [r[0] for r in result.all()]

    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None or (
        user.role != "superadmin"
        and set(instance_ids) - set(user.instances or [])
    ):
        raise HTTPException(status_code=403, detail="Access denied to this instance")

    summaries = []
    for inst_id in instance_ids:
        # MetricsQuery's validator guarantees start_time is set (now-30d default)
        stmt = (
            select(MetricSnapshot)
            .where(
                and_(
                    MetricSnapshot.instance_id == inst_id,
                    MetricSnapshot.timestamp >= query.start_time,
                    MetricSnapshot.timestamp <= query.end_time if query.end_time else True,
                )
            )
            .order_by(MetricSnapshot.timestamp.asc())
        )
        result = await db.execute(stmt)
        snapshots = result.scalars().all()

        if not snapshots:
            summaries.append(
                MetricsSummary(
                    instance_id=inst_id,
                    cpu_avg=0.0,
                    cpu_max=0.0,
                    memory_avg=0.0,
                    memory_max=0.0,
                    disk_avg=0.0,
                    disk_max=0.0,
                    network_in_total=0,
                    network_out_total=0,
                    mail_total_inbound=0,
                    mail_total_outbound=0,
                    period_start=query.start_time,
                    period_end=query.end_time or datetime.utcnow(),
                )
            )
            continue

        cpu_values = [s.cpu_percent for s in snapshots if s.cpu_percent is not None]
        memory_values = [s.memory_percent for s in snapshots if s.memory_percent is not None]
        disk_values = [s.disk_percent for s in snapshots if s.disk_percent is not None]

        # Interval traffic, not lifetime sums: deltas between consecutive
        # snapshots per interface; NULL interface_stats breaks the pair chain
        # and one-sided interfaces contribute nothing.
        network_in = 0
        network_out = 0
        prev: Dict[str, Dict[str, int]] | None = None
        for s in snapshots:
            if not s.interface_stats:
                prev = None
                continue
            cur = {i["name"]: i for i in s.interface_stats}
            if prev is not None:
                for name, iface in cur.items():
                    p = prev.get(name)
                    if p is not None:
                        network_in += max(0, iface.get("rx_bytes", 0) - p.get("rx_bytes", 0))
                        network_out += max(0, iface.get("tx_bytes", 0) - p.get("tx_bytes", 0))
            prev = cur

        mail_inbound = sum(
            s.mail_inbound_count or 0 for s in snapshots
        )
        mail_outbound = sum(
            s.mail_outbound_count or 0 for s in snapshots
        )

        summaries.append(
            MetricsSummary(
                instance_id=inst_id,
                cpu_avg=sum(cpu_values) / len(cpu_values) if cpu_values else 0.0,
                cpu_max=max(cpu_values) if cpu_values else 0.0,
                memory_avg=sum(memory_values) / len(memory_values) if memory_values else 0.0,
                memory_max=max(memory_values) if memory_values else 0.0,
                disk_avg=sum(disk_values) / len(disk_values) if disk_values else 0.0,
                disk_max=max(disk_values) if disk_values else 0.0,
                network_in_total=network_in,
                network_out_total=network_out,
                mail_total_inbound=mail_inbound,
                mail_total_outbound=mail_outbound,
                period_start=min(s.timestamp for s in snapshots),
                period_end=max(s.timestamp for s in snapshots),
            )
        )

    return summaries


async def _mail_cumulative_from_redis(instance_id: int) -> dict | None:
    """Cumulative mail counters persisted by the collector, or None.

    Redis unreachable or the stored value missing/corrupt → None; the
    dashboard then renders without totals instead of failing (same
    graceful philosophy as the collector's _mail_prev_from_redis).
    """
    try:
        from redis.asyncio import Redis

        redis = Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            raw = await redis.get(f"viswall:metrics:mail_cum:{instance_id}")
            parsed = json.loads(raw) if raw else None
            return parsed if isinstance(parsed, dict) else None
        finally:
            await redis.aclose()
    except Exception:
        return None


@router.get("/dashboard/{instance_id}")
async def get_dashboard_data(
    instance_id: int,
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Get all metrics needed for the dashboard"""
    await ensure_instance_access(db, instance_id, user_id)
    # Get latest metric snapshot
    result = await db.execute(
        select(MetricSnapshot)
        .where(MetricSnapshot.instance_id == instance_id)
        .order_by(MetricSnapshot.timestamp.desc())
        .limit(1)
    )
    latest = result.scalar_one_or_none()

    # Get counts
    fw_result = await db.execute(
        select(func.count(FirewallRule.id)).where(
            FirewallRule.instance_id == instance_id
        )
    )
    firewall_rule_count = fw_result.scalar() or 0

    mail_result = await db.execute(
        select(func.count(MailDomain.id)).where(
            MailDomain.instance_id == instance_id
        )
    )
    mail_domain_count = mail_result.scalar() or 0

    vpn_result = await db.execute(
        select(func.count(VPNServer.id)).where(
            VPNServer.instance_id == instance_id
        )
    )
    vpn_server_count = vpn_result.scalar() or 0

    # Build system metrics
    system = {}
    if latest:
        system = {
            "cpu_percent": latest.cpu_percent,
            "memory_percent": latest.memory_percent,
            "memory_used_bytes": latest.memory_used_bytes,
            "memory_total_bytes": latest.memory_total_bytes,
            "disk_percent": latest.disk_percent,
            "disk_used_bytes": latest.disk_used_bytes,
            "disk_total_bytes": latest.disk_total_bytes,
        }

    # Build network metrics
    network = {}
    if latest and latest.interface_stats:
        network = {
            "interfaces": latest.interface_stats,
        }

    # Build mail metrics
    mail = {}
    if latest:
        mail = {
            "queue_size": latest.mail_queue_size,
            "inbound_count": latest.mail_inbound_count,
            "outbound_count": latest.mail_outbound_count,
            "spam_count": latest.mail_spam_count,
            "virus_count": latest.mail_virus_count,
        }

    # Lifetime cumulative totals from the collector's Redis key (written
    # every collection cycle); unavailable → None totals, dashboard still 200
    cum = await _mail_cumulative_from_redis(instance_id)
    mail.update(
        {
            "total_received": cum.get("received") if cum else None,
            "total_delivered": cum.get("delivered") if cum else None,
            "total_spam": cum.get("rejected_spam") if cum else None,
            "total_virus": cum.get("rejected_virus") if cum else None,
            "totals_available": bool(cum),
        }
    )

    return {
        "instance_id": instance_id,
        "firewall_rule_count": firewall_rule_count,
        "mail_domain_count": mail_domain_count,
        "vpn_server_count": vpn_server_count,
        "system": system,
        "network": network,
        "mail": mail,
    }


@router.get("/overview")
async def get_global_overview(
    user_id: int = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Get global overview counts for the main dashboard"""
    user = await db.scalar(select(User).where(User.id == user_id))
    # Non-superadmins see fleet counts scoped to their assigned instances,
    # mirroring list_instances; superadmins see the global fleet.
    scope = (user.instances or []) if user.role != "superadmin" else None

    def _scope(column):
        return column.in_(scope) if scope is not None else True

    fw_result = await db.execute(
        select(func.count(FirewallRule.id)).where(_scope(FirewallRule.instance_id))
    )
    firewall_rule_count = fw_result.scalar() or 0

    mail_result = await db.execute(
        select(func.count(MailDomain.id)).where(_scope(MailDomain.instance_id))
    )
    mail_domain_count = mail_result.scalar() or 0

    vpn_result = await db.execute(
        select(func.count(VPNServer.id)).where(_scope(VPNServer.instance_id))
    )
    vpn_server_count = vpn_result.scalar() or 0

    instance_result = await db.execute(
        select(func.count(Instance.id)).where(_scope(Instance.id))
    )
    instance_count = instance_result.scalar() or 0

    active_instance_result = await db.execute(
        select(func.count(Instance.id)).where(
            and_(_scope(Instance.id), Instance.status == "active")
        )
    )
    active_instance_count = active_instance_result.scalar() or 0

    return {
        "instances": instance_count,
        "active_instances": active_instance_count,
        "firewall_rules": firewall_rule_count,
        "mail_domains": mail_domain_count,
        "vpn_servers": vpn_server_count,
    }
