"""apply_config file generation, command gating, and failure handling."""
from __future__ import annotations

import pytest

from fastapi import HTTPException

from conftest import server_payload, v4_subnet, v6_subnet
import dhcp_agent


@pytest.fixture
def commands_allowed(monkeypatch):
    monkeypatch.setattr(dhcp_agent, "ALLOW_COMMANDS", True)
    recorded: list[dict] = []

    def fake_run(self, args):
        entry = {"skipped": False, "command": args, "returncode": 0}
        recorded.append(entry)
        return entry

    monkeypatch.setattr(dhcp_agent.DHCPAgent, "_run", fake_run)
    return recorded


def failing_run(self, args):
    return {
        "skipped": False,
        "command": args,
        "returncode": 1,
        "stdout": "",
        "stderr": "boom",
    }


def test_apply_writes_both_configs_when_enabled(agent):
    result = agent.apply_config(server_payload([v4_subnet(), v6_subnet()], dhcpv6_enabled=True))

    assert result.success is True
    assert agent.dhcp4_conf.read_text().startswith("{")
    assert agent.dhcp6_conf.read_text().startswith("{")
    assert result.generated_files == [str(agent.dhcp4_conf), str(agent.dhcp6_conf)]
    assert all(item.get("skipped") for item in result.command_results)


def test_apply_respects_disabled_daemons(agent):
    payload = server_payload([v4_subnet()], dhcpv4_enabled=True, dhcpv6_enabled=False)
    result = agent.apply_config(payload)

    assert agent.dhcp4_conf.exists()
    assert not agent.dhcp6_conf.exists()
    assert result.generated_files == [str(agent.dhcp4_conf)]


def test_apply_records_skipped_commands_when_commands_not_allowed(agent):
    payload = server_payload([v4_subnet()], dhcpv4_enabled=True, dhcpv6_enabled=False)
    result = agent.apply_config(payload)

    assert [c["command"] for c in result.command_results] == [
        ["kea-dhcp4", "-t", "-c", str(agent.dhcp4_conf)]
    ]
    assert all(item.get("skipped") for item in result.command_results)


def test_apply_runs_restarts_when_commands_allowed(agent, commands_allowed):
    result = agent.apply_config(server_payload([v4_subnet(), v6_subnet()], dhcpv6_enabled=True))

    commands = [entry["command"] for entry in commands_allowed]
    assert ["kea-dhcp4", "-t", "-c", str(agent.dhcp4_conf)] in commands
    assert ["kea-dhcp6", "-t", "-c", str(agent.dhcp6_conf)] in commands
    assert ["service", "kea-dhcp4-server", "restart"] in commands
    assert ["service", "kea-dhcp6-server", "restart"] in commands
    assert ["service", "kea-ctrl-agent", "restart"] in commands
    assert result.success is True


def test_apply_raises_500_when_a_command_fails(agent, monkeypatch):
    monkeypatch.setattr(dhcp_agent, "ALLOW_COMMANDS", True)
    monkeypatch.setattr(dhcp_agent.DHCPAgent, "_run", failing_run)

    with pytest.raises(HTTPException) as excinfo:
        agent.apply_config(server_payload([v4_subnet()]))

    assert excinfo.value.status_code == 500
    assert excinfo.value.detail["message"] == "Failed to apply DHCP configuration"
    assert excinfo.value.detail["results"][0]["returncode"] == 1


def test_apply_skipped_commands_never_raise(agent):
    """ALLOW_COMMANDS gating: skipped validations cannot fail the apply."""
    result = agent.apply_config(server_payload([v4_subnet()]))
    assert result.success is True
    assert all(item.get("skipped") for item in result.command_results)
