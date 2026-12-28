import pytest
from httpx import AsyncClient
from prometheus_client import generate_latest
from sqlalchemy.exc import OperationalError

from main import app
from shared.database import get_db

pytestmark = pytest.mark.asyncio


def _counter_samples(exposition: str) -> dict[str, float]:
    samples = {}
    for line in exposition.splitlines():
        if line.startswith("http_requests_total{"):
            body = line[len("http_requests_total{") :]
            labels, value = body.rsplit("}", 1)
            samples[labels] = float(value)
    return samples


async def test_metrics_endpoint_label_is_route_template(client: AsyncClient):
    before = _counter_samples(generate_latest().decode())

    r1 = await client.get("/api/v1/instances/1")
    r2 = await client.get("/api/v1/instances/2")
    unmatched_path = "/definitely/unmatched/metrics-cardinality-check"
    r404 = await client.get(unmatched_path)
    assert r1.status_code == r2.status_code
    assert r404.status_code == 404

    exposition_after = generate_latest().decode()
    after = _counter_samples(exposition_after)
    template_key = (
        'endpoint="/api/v1/instances/{instance_id}",'
        f'method="GET",status="{r1.status_code}"'
    )
    assert after[template_key] == before.get(template_key, 0.0) + 2.0
    raw_paths = [
        key
        for key in after
        if 'endpoint="/api/v1/instances/' in key and "{instance_id}" not in key
    ]
    assert raw_paths == []
    unmatched_key = 'endpoint="unmatched",method="GET",status="404"'
    assert after[unmatched_key] == before.get(unmatched_key, 0.0) + 1.0
    assert unmatched_path not in exposition_after


class _FakeSession:
    def __init__(self, error=None):
        self._error = error

    async def execute(self, query):
        if self._error is not None:
            raise self._error
        return None


async def test_health_check(client: AsyncClient):
    async def _healthy_db():
        yield _FakeSession()

    app.dependency_overrides[get_db] = _healthy_db
    try:
        response = await client.get("/health")
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "service": "viswall-api-gateway"}


async def test_health_db_failure(client: AsyncClient):
    async def _broken_db():
        yield _FakeSession(error=OperationalError("SELECT 1", {}, Exception("connection refused")))

    app.dependency_overrides[get_db] = _broken_db
    try:
        response = await client.get("/health")
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy"}


async def test_api_info(client: AsyncClient):
    response = await client.get("/api/v1/")
    assert response.status_code == 200
    data = response.json()
    assert "name" in data
    assert "version" in data
    assert "features" in data
