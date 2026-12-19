"""Shared fixtures and payload factories for the dhcp-agent tests."""
from __future__ import annotations

import os
import sys
from pathlib import Path

# Keep the module-level default paths out of the real filesystem when the
# suite runs in CI (instance paths are overridden per-test anyway).
os.environ.setdefault("KEA_DHCP4_CONF_PATH", "/tmp/kea-test-defaults/kea-dhcp4.conf")
os.environ.setdefault("KEA_DHCP6_CONF_PATH", "/tmp/kea-test-defaults/kea-dhcp6.conf")
os.environ.setdefault("KEA_LEASES4_PATH", "/tmp/kea-test-defaults/leases4.csv")
os.environ.setdefault("KEA_LEASES6_PATH", "/tmp/kea-test-defaults/leases6.csv")

SERVICE_DIR = Path(__file__).resolve().parent.parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import pytest  # noqa: E402

from dhcp_agent import (  # noqa: E402
    DHCPAgent,
    DHCPOptionPayload,
    DHCPPoolPayload,
    DHCPReservationPayload,
    DHCPSubnetPayload,
    DHCPServerConfigPayload,
)


def v4_subnet(**overrides) -> DHCPSubnetPayload:
    base: dict = {
        "id": 1,
        "name": "lan",
        "subnet": "192.168.20.0/24",
        "interface": "eth0",
        "routers": ["192.168.20.1"],
        "dns_servers": ["192.168.20.1"],
        "domain_name": "lan.example",
        "ntp_servers": ["192.168.20.1"],
        "pools": [
            DHCPPoolPayload(
                id=1, start_address="192.168.20.100", end_address="192.168.20.200"
            )
        ],
        "reservations": [
            DHCPReservationPayload(
                id=1,
                hostname="printer",
                ip_address="192.168.20.50",
                hw_address="aa:bb:cc:dd:ee:ff",
            )
        ],
        "options": [
            DHCPOptionPayload(
                id=1,
                option_code=42,
                option_name="time-servers",
                option_value="192.168.20.1",
            )
        ],
    }
    base.update(overrides)
    return DHCPSubnetPayload(**base)


def v6_subnet(**overrides) -> DHCPSubnetPayload:
    base: dict = {
        "id": 2,
        "name": "lan6",
        "subnet": "fd00:42:20::/64",
        "interface": "eth0",
        "type": "v6",
        "dns_servers": ["fd00:42:20::1"],
        "domain_name": "lan.example",
        "ntp_servers": ["fd00:42:20::1"],
        "delegated_prefix_length": 60,
        "pools": [
            DHCPPoolPayload(
                id=2,
                start_address="fd00:42:20::100",
                end_address="fd00:42:20::1ff",
                type="v6",
            )
        ],
        "reservations": [
            DHCPReservationPayload(
                id=2,
                hostname="nas6",
                ip_address="fd00:42:20::50",
                hw_address="00:11:22:33:44:55:66:77",
                type="v6",
            )
        ],
    }
    base.update(overrides)
    return DHCPSubnetPayload(**base)


def server_payload(subnets, **overrides) -> DHCPServerConfigPayload:
    base: dict = {
        "server_id": 1,
        "name": "viswall-dhcp",
        "subnets": list(subnets),
    }
    base.update(overrides)
    return DHCPServerConfigPayload(**base)


@pytest.fixture
def agent(tmp_path: Path) -> DHCPAgent:
    """A DHCPAgent whose file paths live under tmp_path."""
    agent = DHCPAgent()
    agent.dhcp4_conf = tmp_path / "kea" / "kea-dhcp4.conf"
    agent.dhcp6_conf = tmp_path / "kea" / "kea-dhcp6.conf"
    agent.leases4_path = tmp_path / "kea" / "leases4.csv"
    agent.leases6_path = tmp_path / "kea" / "leases6.csv"
    return agent
