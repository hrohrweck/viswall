"""API-surface tests: X-Instance-Key auth and apply wiring."""

from __future__ import annotations

import base64
import subprocess
import uuid

import pytest
from fastapi.testclient import TestClient

from viswall_dns_agent import agent as agent_module
from viswall_dns_agent import api as api_module
from viswall_dns_agent.agent import DNSAgent
from viswall_dns_agent.config import AgentConfig

# Generated per test run — the fixture key value must never look like a
# real credential that leaked into the repo.
TEST_AGENT_KEY = "vw-test-" + uuid.uuid4().hex

# Valid base64 (the agent's TSIG secret validator requires it).
TEST_TSIG_SECRET = base64.b64encode(b"0" * 32).decode("ascii")


def _config(tmp_path, api_key: str | None, allow_commands: bool = False) -> AgentConfig:
    return AgentConfig(
        named_conf_path=str(tmp_path / "named.conf.local"),
        named_options_path=str(tmp_path / "named.conf.options"),
        zones_dir=str(tmp_path / "zones"),
        keys_dir=str(tmp_path / "keys"),
        allow_commands=allow_commands,
        instance_api_key=api_key,
        gateway_url=None,
        instance_id=None,
        heartbeat_interval=30,
        api_host="127.0.0.1",
        api_port=8082,
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    cfg = _config(tmp_path, api_key=TEST_AGENT_KEY)
    monkeypatch.setattr(api_module, "config", cfg)
    monkeypatch.setattr(api_module, "agent", DNSAgent(cfg))
    return TestClient(api_module.app)


@pytest.fixture
def commands_client(tmp_path, monkeypatch):
    cfg = _config(tmp_path, api_key=TEST_AGENT_KEY, allow_commands=True)
    monkeypatch.setattr(api_module, "config", cfg)
    monkeypatch.setattr(api_module, "agent", DNSAgent(cfg))
    return TestClient(api_module.app)


def _checkconf_ok(argv, **kwargs):
    # Always rc=0, so it answers named-checkconf AND named-checkzone.
    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


def _seed_conf_files() -> None:
    """Put sentinel bytes in both conf files so byte-identity is checkable."""
    api_module.agent.named_options_path.write_bytes(b"// previous options\n")
    api_module.agent.named_conf_path.write_bytes(b"// previous local\n")


def _conf_bytes() -> tuple[bytes, bytes]:
    return (
        api_module.agent.named_options_path.read_bytes(),
        api_module.agent.named_conf_path.read_bytes(),
    )


def _payload() -> dict:
    return {
        "server_id": 1,
        "name": "node0-dns",
        "is_recursive": False,
        "allow_transfer": ["93.111.66.28"],
        "also_notify": ["93.111.66.28"],
        "zones": [
            {
                "id": 1,
                "name": "example.com",
                "zone_type": "master",
                "serial": 2026090512,
                "refresh": 3600,
                "retry": 600,
                "expire": 86400,
                "minimum_ttl": 3600,
                "records": [
                    {
                        "name": "@",
                        "record_type": "SOA",
                        "content": "dns1.example.com. admin.example.com. 2026090512 3600 600 86400 3600",
                    }
                ],
            }
        ],
    }


def _apply(client, payload=None, headers=None):
    return client.post(
        "/dns/apply",
        json=payload or _payload(),
        headers=headers or {"X-Instance-Key": TEST_AGENT_KEY},
    )


def test_health_when_unauthenticated(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["auth_configured"] is True


def test_apply_when_key_missing(client) -> None:
    response = client.post("/dns/apply", json=_payload())
    assert response.status_code == 401


def test_apply_when_key_wrong(client) -> None:
    response = client.post(
        "/dns/apply", json=_payload(), headers={"X-Instance-Key": "wrong"}
    )
    assert response.status_code == 401


def test_apply_when_key_correct_writes_config(client, monkeypatch) -> None:
    # named-checkconf is absent on the test host — fake a passing check.
    monkeypatch.setattr(agent_module.subprocess, "run", _checkconf_ok)
    response = _apply(client)
    assert response.status_code == 200
    assert response.json()["success"] is True
    options = (api_module.agent.named_options_path).read_text()
    local = (api_module.agent.named_conf_path).read_text()
    assert "recursion no;" in options
    assert 'zone "example.com" {' in local
    # atomic replace leaves no temp files behind
    leftovers = list(api_module.agent.named_conf_path.parent.glob(".*.tmp"))
    assert leftovers == []


def test_apply_when_checkconf_rejects_keeps_files_byte_identical(
    client, monkeypatch
) -> None:
    _seed_conf_files()
    before = _conf_bytes()

    def rejected(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 2, stdout="", stderr="zone example.com/IN: loading failure"
        )

    monkeypatch.setattr(agent_module.subprocess, "run", rejected)
    response = _apply(client)
    assert response.status_code == 400
    assert "named-checkconf rejected" in response.json()["detail"]
    assert _conf_bytes() == before


def test_apply_when_checkconf_binary_missing_never_writes(client) -> None:
    # the test host has no named-checkconf, so the real FileNotFoundError
    # path is exercised without a fake
    _seed_conf_files()
    before = _conf_bytes()

    response = _apply(client)
    assert response.status_code == 400
    assert "named-checkconf not available" in response.json()["detail"]
    assert _conf_bytes() == before


def test_apply_when_reload_fails_restores_previous_files(
    commands_client, monkeypatch
) -> None:
    _seed_conf_files()
    before = _conf_bytes()

    def fake_tools(argv, **kwargs):
        if argv[0] == "named-checkconf":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[0] == "named-checkzone":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[0] == "rndc":
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="rndc: reload failed")
        raise AssertionError(f"unexpected subprocess argv in test: {argv}")

    monkeypatch.setattr(agent_module.subprocess, "run", fake_tools)
    response = _apply(commands_client)
    assert response.status_code == 500
    assert "Failed to reload BIND" in response.json()["detail"]["message"]
    assert _conf_bytes() == before


def test_apply_when_reload_succeeds_keeps_new_files(
    commands_client, monkeypatch
) -> None:
    _seed_conf_files()

    def fake_tools(argv, **kwargs):
        if argv[0] == "named-checkconf":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[0] == "named-checkzone":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[0] == "rndc":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess argv in test: {argv}")

    monkeypatch.setattr(agent_module.subprocess, "run", fake_tools)
    response = _apply(commands_client)
    assert response.status_code == 200
    assert response.json()["success"] is True
    options, local = _conf_bytes()
    assert b"recursion no;" in options
    assert b'zone "example.com" {' in local
    assert b"// previous" not in options + local


def test_apply_when_dnssec_enabled_refused_before_any_write(client) -> None:
    _seed_conf_files()
    before = _conf_bytes()
    payload = _payload()
    payload["zones"][0]["dnssec_enabled"] = True

    response = _apply(client, payload)
    assert response.status_code == 400
    assert response.json()["detail"] == "DNSSEC signing is not implemented (zone example.com)"
    assert _conf_bytes() == before


def test_apply_with_poisoned_tsig_key_name_gets_422_writes_nothing(
    client,
) -> None:
    _seed_conf_files()
    before = _conf_bytes()
    payload = _payload()
    payload["tsig_keys"] = [
        {
            "id": 1,
            "name": 'x"; zone "evil" { type master; file "/tmp/evil"; }; key "y',
            "secret": TEST_TSIG_SECRET,
        }
    ]

    response = _apply(client, payload)
    assert response.status_code == 422
    assert _conf_bytes() == before


def test_apply_with_caa_record_succeeds_and_renders_verbatim(client, monkeypatch) -> None:
    monkeypatch.setattr(agent_module.subprocess, "run", _checkconf_ok)
    payload = _payload()
    payload["zones"][0]["records"].append(
        {"name": "@", "record_type": "CAA", "content": '0 issue "letsencrypt.org"'}
    )

    response = _apply(client, payload)
    assert response.status_code == 200
    zone_file = api_module.agent.zones_path / "zone-1-example.com.db"
    assert '0 issue "letsencrypt.org"' in zone_file.read_text()


def test_apply_when_checkconf_rejects_keeps_zone_files_untouched(
    client, monkeypatch
) -> None:
    _seed_conf_files()
    zone_file = api_module.agent.zones_path / "zone-1-example.com.db"
    zone_file.write_bytes(b"; previous zone content\n")
    before_conf = _conf_bytes()
    before_zone = zone_file.read_bytes()

    def rejected(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 2, stdout="", stderr="zone example.com/IN: loading failure"
        )

    monkeypatch.setattr(agent_module.subprocess, "run", rejected)
    response = _apply(client)
    assert response.status_code == 400
    assert "named-checkconf rejected" in response.json()["detail"]
    assert zone_file.read_bytes() == before_zone
    assert _conf_bytes() == before_conf


def test_apply_with_slave_zone_writes_no_db_file(client, monkeypatch) -> None:
    monkeypatch.setattr(agent_module.subprocess, "run", _checkconf_ok)
    payload = _payload()
    payload["zones"] = [
        {
            "id": 2,
            "name": "replica.example.com",
            "zone_type": "slave",
            "master_server_address": "192.0.2.10",
            "serial": 2026090512,
            "refresh": 3600,
            "retry": 600,
            "expire": 86400,
            "minimum_ttl": 3600,
            "records": [
                {
                    "name": "@",
                    "record_type": "SOA",
                    "content": "dns1.example.com. admin.example.com. 2026090512 3600 600 86400 3600",
                }
            ],
        }
    ]

    response = _apply(client, payload)
    assert response.status_code == 200
    assert list(api_module.agent.zones_path.iterdir()) == []
    local = (api_module.agent.named_conf_path).read_text()
    assert 'zone "replica.example.com" {' in local
    expected_path = str(api_module.agent.zones_path / "zone-2-replica.example.com.db")
    assert f'file "{expected_path}"' in local


def test_apply_when_checkzone_rejects_writes_nothing(client, monkeypatch) -> None:
    _seed_conf_files()
    zone_file = api_module.agent.zones_path / "zone-1-example.com.db"
    zone_file.write_bytes(b"; previous zone content\n")
    before_conf = _conf_bytes()
    before_zone = zone_file.read_bytes()

    def fake_tools(argv, **kwargs):
        if argv[0] == "named-checkconf":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[0] == "named-checkzone":
            return subprocess.CompletedProcess(
                argv, 1, stdout="", stderr="zone example.com/IN: CAA rdata: unbalanced quotes"
            )
        raise AssertionError(f"unexpected subprocess argv in test: {argv}")

    monkeypatch.setattr(agent_module.subprocess, "run", fake_tools)
    response = _apply(client)
    assert response.status_code == 400
    assert "named-checkzone rejected" in response.json()["detail"]
    assert zone_file.read_bytes() == before_zone
    assert _conf_bytes() == before_conf


def test_apply_when_checkzone_binary_missing_writes_nothing(client, monkeypatch) -> None:
    _seed_conf_files()
    before = _conf_bytes()

    def conf_ok_but_no_checkzone(argv, **kwargs):
        if argv[0] == "named-checkconf":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(agent_module.subprocess, "run", conf_ok_but_no_checkzone)
    response = _apply(client)
    assert response.status_code == 400
    assert "named-checkzone not available" in response.json()["detail"]
    assert _conf_bytes() == before
    assert not (api_module.agent.zones_path / "zone-1-example.com.db").exists()


def test_reload_when_key_missing(client) -> None:
    response = client.post("/dns/reload")
    assert response.status_code == 401


def test_status_when_key_missing(client) -> None:
    response = client.get("/dns/status")
    assert response.status_code == 401


def test_mutations_when_api_key_not_configured(tmp_path, monkeypatch) -> None:
    cfg = _config(tmp_path, api_key=None)
    monkeypatch.setattr(api_module, "config", cfg)
    monkeypatch.setattr(api_module, "agent", DNSAgent(cfg))
    unconfigured = TestClient(api_module.app)
    response = unconfigured.post("/dns/apply", json=_payload())
    assert response.status_code == 503
    assert "INSTANCE_API_KEY" in response.json()["detail"]
