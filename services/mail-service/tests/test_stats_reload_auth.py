"""Tests for X-Instance-Key auth on the mail agent /stats and /reload endpoints."""
import pytest
from fastapi.testclient import TestClient

import mail_agent

KEY = "test-key-123"
HEADERS = {"X-Instance-Key": KEY}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    """Agent with the instance key set and log/state paths pointed at tmp_path."""
    monkeypatch.setattr(mail_agent, "INSTANCE_API_KEY", KEY)
    monkeypatch.setattr(mail_agent, "MAIL_LOG_PATH", str(tmp_path / "mainlog"))
    monkeypatch.setattr(mail_agent, "MAIL_LOG_ROTATED_PATH", str(tmp_path / "mainlog.1"))
    monkeypatch.setattr(
        mail_agent, "MAIL_STATS_STATE_PATH", str(tmp_path / "mail-stats.json")
    )
    return TestClient(mail_agent.app)


class TestStatsAuth:
    def test_missing_key_header_is_401(self, client):
        assert client.get("/stats").status_code == 401

    def test_wrong_key_is_401(self, client):
        assert client.get("/stats", headers={"X-Instance-Key": "wrong"}).status_code == 401

    def test_unset_key_is_503(self, monkeypatch):
        monkeypatch.setattr(mail_agent, "INSTANCE_API_KEY", None)
        client = TestClient(mail_agent.app)
        assert client.get("/stats", headers=HEADERS).status_code == 503

    def test_correct_key_is_200(self, client):
        # No log file and no exim4 on the test host → both fields are None.
        response = client.get("/stats", headers=HEADERS)
        assert response.status_code == 200
        assert response.json() == {"queue_length": None, "mail": None}


class TestReloadAuth:
    def test_missing_key_header_is_401(self, client, monkeypatch):
        ran = []
        monkeypatch.setattr(
            mail_agent, "_run", lambda cmd, timeout=30: ran.append(cmd) or (0, "")
        )
        assert client.post("/reload").status_code == 401
        assert ran == []  # no shell side effects without auth

    def test_wrong_key_is_401(self, client, monkeypatch):
        ran = []
        monkeypatch.setattr(
            mail_agent, "_run", lambda cmd, timeout=30: ran.append(cmd) or (0, "")
        )
        assert (
            client.post("/reload", headers={"X-Instance-Key": "wrong"}).status_code == 401
        )
        assert ran == []

    def test_unset_key_is_503(self, monkeypatch):
        monkeypatch.setattr(mail_agent, "INSTANCE_API_KEY", None)
        client = TestClient(mail_agent.app)
        assert client.post("/reload", headers=HEADERS).status_code == 503

    def test_correct_key_reloads(self, client, monkeypatch):
        ran = []
        monkeypatch.setattr(
            mail_agent, "_run", lambda cmd, timeout=30: ran.append(cmd) or (0, "")
        )
        response = client.post("/reload", headers=HEADERS)
        assert response.status_code == 200
        assert response.json() == {"reloaded": True}
        assert ["pkill", "-HUP", "-x", "exim4"] in ran
        assert ["doveadm", "reload"] in ran
