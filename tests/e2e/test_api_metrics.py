"""Metrics API tests (capability metrics): snapshots collected by the
gateway's background collector (METRICS_INTERVAL=2 in the e2e compose
override) and exposed through the REST surface.

No sleep-based waits: every state change is polled with a deadline via
lib.api_contract.poll_until. The ``viswall:metrics:*`` Redis keys are
flushed per test through a minimal RESP client over a raw socket
(lib.api_contract.redis_command, stdlib only - the e2e venv has no
redis-py and ``docker exec redis-cli`` would need the docker CLI inside
the pytest process); the collector's next cycle re-acquiring its lock is
the observable that the loop is alive against the live Redis.
"""
from __future__ import annotations

import pytest

from lib.api_contract import (
    PollTimeout,
    flush_metrics_keys,
    metrics_keys,
    poll_until,
)

pytestmark = [
    pytest.mark.metrics,
    pytest.mark.container,
]

POLL_DEADLINE = 30.0


def test_collector_writes_real_snapshots_for_instance_1(api_client) -> None:
    # /latest answers a placeholder (id=0) until the first collection
    # cycle lands; poll for the observable flip to a persisted row.
    def latest_snapshot() -> dict:
        response = api_client.get("/metrics/latest/1")
        assert response.status_code == 200, response.text
        snapshot = response.json()
        return snapshot if snapshot["id"] != 0 else {}

    snapshot = poll_until(
        latest_snapshot,
        deadline_seconds=POLL_DEADLINE,
        description="metrics collector writing snapshots for instance 1",
    )
    assert snapshot["instance_id"] == 1
    # system telemetry is real host data (psutil on /host/proc)
    assert snapshot["cpu_percent"] is not None
    assert snapshot["memory_percent"] is not None
    assert snapshot["timestamp"]


def test_query_and_summary_expose_the_snapshots(api_client) -> None:
    def has_snapshot() -> list:
        response = api_client.post("/metrics/query", json={"instance_ids": [1]})
        assert response.status_code == 200, response.text
        rows = response.json()
        return rows if rows else []

    rows = poll_until(
        has_snapshot,
        deadline_seconds=POLL_DEADLINE,
        description="POST /metrics/query returning collected snapshots",
    )
    assert all(row["instance_id"] == 1 for row in rows)

    summary = api_client.post("/metrics/summary", json={"instance_ids": [1]})
    assert summary.status_code == 200, summary.text
    summaries = summary.json()
    assert [s["instance_id"] for s in summaries] == [1]
    mine = summaries[0]
    assert mine["cpu_max"] >= mine["cpu_avg"] >= 0.0
    assert mine["period_start"] <= mine["period_end"]


def test_dashboard_and_overview_shapes(api_client) -> None:
    dashboard = api_client.get("/metrics/dashboard/1")
    assert dashboard.status_code == 200, dashboard.text
    body = dashboard.json()
    assert body["instance_id"] == 1
    for key in ("firewall_rule_count", "mail_domain_count", "vpn_server_count"):
        assert isinstance(body[key], int)
    assert "totals_available" in body["mail"]

    overview = api_client.get("/metrics/overview")
    assert overview.status_code == 200, overview.text
    counts = overview.json()
    # the bootstrap handshake enrolled exactly one instance
    assert counts["instances"] == 1
    assert counts["active_instances"] >= 0
    assert isinstance(counts["firewall_rules"], int)


def test_metrics_redis_keys_reappear_after_flush(api_client) -> None:
    # the collector's dedup lock is a viswall:metrics:* key: flushing the
    # family and watching the lock come back proves the loop cycles
    # against the run's live Redis (and that a flush can't kill it).
    before = metrics_keys()
    assert before, "collector lock expected before the flush"

    deleted = flush_metrics_keys()
    assert set(deleted) == set(before)
    assert metrics_keys() == []

    try:
        poll_until(
            metrics_keys,
            deadline_seconds=POLL_DEADLINE,
            interval=1.0,
            description="viswall:metrics:* keys reappearing after flush",
        )
    except PollTimeout as exc:
        raise AssertionError(
            "collector did not rewrite its Redis keys after flush "
            f"(before: {sorted(before)})"
        ) from exc

    # the API surface is unaffected by the flush
    assert api_client.get("/metrics/latest/1").status_code == 200
