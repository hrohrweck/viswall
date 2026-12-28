"""Tests for the /metrics/query and /metrics/summary caps.

MetricsQuery rejects windows over 30 days (422) and defaults an omitted
start_time to now-30d at the schema level; /metrics/query returns at most
the 50,000 newest snapshots.
"""

import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from main import app
from shared.database import get_db
from shared.models import Base, Instance, MetricSnapshot, User
from shared.security import get_password_hash

pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

QUERY_ROW_LIMIT = 50_000
WINDOW_DAYS = 30


@pytest_asyncio.fixture(autouse=True)
async def setup_database():
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def metric_instance():
    async with TestSessionLocal() as session:
        instance = Instance(
            name="metrics-router-node",
            hostname="node.example.local",
            api_endpoint="https://node.example.local/api/v1",
            api_key="vw-test-" + uuid.uuid4().hex,
            status="active",
        )
        session.add(instance)
        await session.commit()
        await session.refresh(instance)
        yield instance


@pytest_asyncio.fixture
async def metrics_user(metric_instance):
    async with TestSessionLocal() as session:
        user = User(
            username="metricsquery",
            email="metricsquery@example.com",
            password_hash=get_password_hash("metricsquerypass"),
            auth_backend="local",
            role="admin",
            is_active=True,
            instances=[metric_instance.id],
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


async def override_get_db():
    async with TestSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def query_client(client: AsyncClient):
    """App client with get_db pointed at this file's SQLite engine."""
    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    yield client
    if previous_override is None:
        app.dependency_overrides.pop(get_db, None)
    else:
        app.dependency_overrides[get_db] = previous_override


async def _authed_headers(query_client: AsyncClient) -> dict:
    login = await query_client.post(
        "/api/v1/auth/login",
        json={"username": "metricsquery", "password": "metricsquerypass"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_query_window_over_30_days_rejected_at_30_accepted(
    query_client, metric_instance, metrics_user
):
    """start/end 40 days apart → 422; an exact 30-day window is accepted."""
    headers = await _authed_headers(query_client)
    now = datetime.utcnow()

    response = await query_client.post(
        "/api/v1/metrics/query",
        json={
            "instance_ids": [metric_instance.id],
            "start_time": (now - timedelta(days=40)).isoformat(),
            "end_time": now.isoformat(),
        },
        headers=headers,
    )
    assert response.status_code == 422

    boundary = await query_client.post(
        "/api/v1/metrics/query",
        json={
            "instance_ids": [metric_instance.id],
            "start_time": (now - timedelta(days=WINDOW_DAYS)).isoformat(),
            "end_time": now.isoformat(),
        },
        headers=headers,
    )
    assert boundary.status_code == 200
    assert boundary.json() == []


async def test_query_start_time_only_capped_against_effective_now(
    query_client, metric_instance, metrics_user
):
    """start_time 40 days back with end_time omitted → 422: the cap compares
    against the effective end (now), so a bare old start_time cannot widen
    the window past 30 days."""
    headers = await _authed_headers(query_client)

    response = await query_client.post(
        "/api/v1/metrics/query",
        json={
            "instance_ids": [metric_instance.id],
            "start_time": (datetime.utcnow() - timedelta(days=40)).isoformat(),
        },
        headers=headers,
    )
    assert response.status_code == 422


async def test_query_without_start_time_defaults_to_30_day_window(
    query_client, metric_instance, metrics_user
):
    """start_time omitted → schema fills now-30d: the 31-day-old snapshot is
    out, the 1-day-old one is in, and /summary agrees on the window."""
    headers = await _authed_headers(query_client)
    old_ts = datetime.utcnow() - timedelta(days=WINDOW_DAYS + 1)
    recent_ts = datetime.utcnow() - timedelta(days=1)
    async with TestSessionLocal() as session:
        session.add_all(
            [
                MetricSnapshot(instance_id=metric_instance.id, timestamp=old_ts),
                MetricSnapshot(instance_id=metric_instance.id, timestamp=recent_ts),
            ]
        )
        await session.commit()

    response = await query_client.post(
        "/api/v1/metrics/query",
        json={"instance_ids": [metric_instance.id]},
        headers=headers,
    )
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    assert datetime.fromisoformat(rows[0]["timestamp"]) == recent_ts

    summary = await query_client.post(
        "/api/v1/metrics/summary",
        json={"instance_ids": [metric_instance.id]},
        headers=headers,
    )
    assert summary.status_code == 200
    summaries = summary.json()
    assert [s["instance_id"] for s in summaries] == [metric_instance.id]
    assert datetime.fromisoformat(summaries[0]["period_start"]) == recent_ts
    assert datetime.fromisoformat(summaries[0]["period_end"]) == recent_ts


async def test_query_response_capped_at_50_000_rows(
    query_client, metric_instance, metrics_user
):
    """More matching snapshots than the cap → exactly the newest 50,000 rows."""
    headers = await _authed_headers(query_client)
    now = datetime.utcnow()
    async with TestSessionLocal() as session:
        await session.execute(
            insert(MetricSnapshot),
            [
                {"instance_id": metric_instance.id, "timestamp": now, "cpu_percent": 1.0}
                for _ in range(QUERY_ROW_LIMIT + 1)
            ],
        )
        await session.commit()

    response = await query_client.post(
        "/api/v1/metrics/query",
        json={"instance_ids": [metric_instance.id]},
        headers=headers,
    )
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == QUERY_ROW_LIMIT
    assert all(row["instance_id"] == metric_instance.id for row in rows)


async def test_summary_network_totals_are_true_interval_deltas(
    query_client, metric_instance, metrics_user
):
    """Monotonic counters across 3 snapshots: /summary totals are pairwise
    deltas, not lifetime sums; an interface first seen in the last sample
    (eth2) contributes nothing until it has a previous sample."""
    headers = await _authed_headers(query_client)
    base = datetime.utcnow() - timedelta(hours=3)
    async with TestSessionLocal() as session:
        session.add_all(
            [
                MetricSnapshot(
                    instance_id=metric_instance.id,
                    timestamp=base,
                    interface_stats=[
                        {"name": "eth0", "rx_bytes": 100, "tx_bytes": 10},
                        {"name": "eth1", "rx_bytes": 1000, "tx_bytes": 100},
                    ],
                ),
                MetricSnapshot(
                    instance_id=metric_instance.id,
                    timestamp=base + timedelta(hours=1),
                    interface_stats=[
                        {"name": "eth0", "rx_bytes": 250, "tx_bytes": 30},
                        {"name": "eth1", "rx_bytes": 1050, "tx_bytes": 120},
                    ],
                ),
                MetricSnapshot(
                    instance_id=metric_instance.id,
                    timestamp=base + timedelta(hours=2),
                    interface_stats=[
                        {"name": "eth0", "rx_bytes": 400, "tx_bytes": 45},
                        {"name": "eth1", "rx_bytes": 1200, "tx_bytes": 200},
                        {"name": "eth2", "rx_bytes": 99_999, "tx_bytes": 1},
                    ],
                ),
            ]
        )
        await session.commit()

    response = await query_client.post(
        "/api/v1/metrics/summary",
        json={"instance_ids": [metric_instance.id]},
        headers=headers,
    )
    assert response.status_code == 200
    summaries = response.json()
    assert [s["instance_id"] for s in summaries] == [metric_instance.id]
    # eth0 rx 150+150, eth1 rx 50+150, eth2 one-sided -> 0
    assert summaries[0]["network_in_total"] == 500
    # eth0 tx 20+15, eth1 tx 20+80, eth2 one-sided -> 0
    assert summaries[0]["network_out_total"] == 135


async def test_summary_clamps_counter_reset_to_zero(
    query_client, metric_instance, metrics_user
):
    """A counter drop mid-series (host reboot) clamps that pair's delta
    to 0; growth in the following pair still counts."""
    headers = await _authed_headers(query_client)
    base = datetime.utcnow() - timedelta(hours=2)
    async with TestSessionLocal() as session:
        session.add_all(
            [
                MetricSnapshot(
                    instance_id=metric_instance.id,
                    timestamp=base,
                    interface_stats=[{"name": "eth0", "rx_bytes": 1000, "tx_bytes": 500}],
                ),
                MetricSnapshot(
                    instance_id=metric_instance.id,
                    timestamp=base + timedelta(hours=1),
                    interface_stats=[{"name": "eth0", "rx_bytes": 50, "tx_bytes": 20}],
                ),
                MetricSnapshot(
                    instance_id=metric_instance.id,
                    timestamp=base + timedelta(hours=2),
                    interface_stats=[{"name": "eth0", "rx_bytes": 150, "tx_bytes": 120}],
                ),
            ]
        )
        await session.commit()

    response = await query_client.post(
        "/api/v1/metrics/summary",
        json={"instance_ids": [metric_instance.id]},
        headers=headers,
    )
    assert response.status_code == 200
    summary = response.json()[0]
    # pair 1 resets -> max(0, ...) = 0; pair 2 grows -> 100
    assert summary["network_in_total"] == 100
    assert summary["network_out_total"] == 100


async def test_summary_null_interface_stats_breaks_pair_chain(
    query_client, metric_instance, metrics_user
):
    """A NULL interface_stats snapshot breaks the pair chain: the pairs
    spanning the gap contribute nothing and pairing resumes from the first
    snapshot after the gap; period_start/end stay first/last timestamps."""
    headers = await _authed_headers(query_client)
    base = datetime.utcnow() - timedelta(hours=4)
    samples = [
        (base, [{"name": "eth0", "rx_bytes": 100, "tx_bytes": 1000}]),
        (base + timedelta(hours=1), [{"name": "eth0", "rx_bytes": 250, "tx_bytes": 1100}]),
        (base + timedelta(hours=2), None),
        (base + timedelta(hours=3), [{"name": "eth0", "rx_bytes": 400, "tx_bytes": 1400}]),
        (base + timedelta(hours=4), [{"name": "eth0", "rx_bytes": 550, "tx_bytes": 1600}]),
    ]
    async with TestSessionLocal() as session:
        session.add_all(
            [
                MetricSnapshot(
                    instance_id=metric_instance.id, timestamp=ts, interface_stats=stats
                )
                for ts, stats in samples
            ]
        )
        await session.commit()

    response = await query_client.post(
        "/api/v1/metrics/summary",
        json={"instance_ids": [metric_instance.id]},
        headers=headers,
    )
    assert response.status_code == 200
    summary = response.json()[0]
    # pairs (t1,t2) 150/100 and (t4,t5) 150/200; gap-spanning pairs -> 0
    assert summary["network_in_total"] == 300
    assert summary["network_out_total"] == 300
    assert datetime.fromisoformat(summary["period_start"]) == samples[0][0]
    assert datetime.fromisoformat(summary["period_end"]) == samples[-1][0]
