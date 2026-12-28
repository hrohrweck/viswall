"""Tests for metrics schema validation.

Timestamps are stored naive-UTC in the database; clients send ISO strings
that Pydantic parses into timezone-aware datetimes. MetricsQuery must
normalize them to naive UTC — asyncpg rejects aware datetimes against
naive TIMESTAMP columns, which 500'd every historical metrics query.
"""

from datetime import datetime, timedelta, timezone

from shared.schemas import MetricsQuery, to_naive_utc

# Recent (inside the 30-day window): the normalization tests must not trip
# MetricsQuery's window cap, which now also fires when end_time is omitted.
BASE = (datetime.utcnow() - timedelta(days=1)).replace(microsecond=0)


def test_metrics_query_strips_utc_z_suffix():
    query = MetricsQuery(start_time=BASE.strftime("%Y-%m-%dT%H:%M:%S.000Z"))

    assert query.start_time == BASE
    assert query.start_time.tzinfo is None


def test_metrics_query_converts_offset_to_utc_and_strips_it():
    query = MetricsQuery(
        start_time=(BASE + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+02:00")
    )

    assert query.start_time == BASE
    assert query.start_time.tzinfo is None


def test_metrics_query_keeps_naive_values():
    query = MetricsQuery(start_time=BASE.strftime("%Y-%m-%dT%H:%M:%S"))

    assert query.start_time == BASE
    assert query.start_time.tzinfo is None


def test_metrics_query_end_time_normalized():
    query = MetricsQuery(
        end_time=datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    )

    assert query.end_time == datetime(2026, 10, 10, 12, 0)
    assert query.end_time.tzinfo is None


def test_to_naive_utc_handles_none():
    assert to_naive_utc(None) is None
