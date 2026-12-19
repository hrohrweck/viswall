"""Lease CSV parsing (with/without header) and lease release."""
from __future__ import annotations

import pytest

from fastapi import HTTPException

V4_HEADER = (
    "address,hwaddr,client_id,valid_lifetime,expire,subnet_id,"
    "fqdn_fwd,fqdn_rev,hostname,state,user_context,pool_id\n"
)
V4_ROW = "192.168.20.50,aa:bb:cc:dd:ee:ff,aa:bb:cc:dd:ee:ff,3600,2026-12-19 12:00:00,1,false,false,printer,active,,3\n"
V4_HEADERLESS = (
    "192.168.20.50,aa:bb:cc:dd:ee:ff,,3600,2026-12-19 12:00:00,1,"
    "false,false,printer,active,,3\n"
    "192.168.20.51,aa:bb:cc:dd:ee:00,,3600,2026-12-19 12:01:00,1,"
    "false,false,,active,,3\n"
)
V6_HEADERLESS = (
    "fd00:42:20::50,00:11:22:33:44:55:66:77,0,3600,2026-12-19 12:00:00,2,"
    "0,0,1,ia-na,1234,false,false,nas6,active,,7\n"
)


def write_leases(agent, text: str, v6: bool = False) -> None:
    path = agent.leases6_path if v6 else agent.leases4_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_parse_leases_missing_file_is_empty(agent):
    assert agent.list_leases() == []


def test_parse_leases_empty_file_is_empty(agent):
    write_leases(agent, "")
    assert agent.list_leases() == []


def test_parse_leases_v4_with_header(agent):
    write_leases(agent, V4_HEADER + V4_ROW)
    leases = agent.list_leases()

    assert len(leases) == 1
    lease = leases[0]
    assert lease.ip_address == "192.168.20.50"
    assert lease.hw_address == "aa:bb:cc:dd:ee:ff"
    assert lease.hostname == "printer"
    assert lease.state == "active"
    assert lease.subnet_id == "1"
    assert lease.pool_id == "3"
    assert lease.type == "v4"


def test_parse_leases_v4_positional_without_header(agent):
    write_leases(agent, V4_HEADERLESS)
    leases = agent.list_leases()

    assert [l.ip_address for l in leases] == ["192.168.20.50", "192.168.20.51"]
    assert leases[0].hostname == "printer"
    assert leases[1].hostname is None  # empty column becomes None, not ""


def test_parse_leases_v6_positional_maps_duid_and_iaid(agent):
    write_leases(agent, V6_HEADERLESS, v6=True)
    leases = agent.list_leases()

    assert len(leases) == 1
    lease = leases[0]
    assert lease.ip_address == "fd00:42:20::50"
    assert lease.hw_address == "00:11:22:33:44:55:66:77"  # duid
    assert lease.client_id == "0"  # iaid
    assert lease.type == "v6"


def test_parse_leases_skips_rows_without_address(agent):
    write_leases(agent, V4_HEADER + "\n" + V4_ROW)
    assert [l.ip_address for l in agent.list_leases()] == ["192.168.20.50"]


def test_list_leases_merges_v4_and_v6_sorted_by_ip(agent):
    write_leases(agent, V4_HEADER + V4_ROW)
    write_leases(agent, V6_HEADERLESS, v6=True)
    leases = agent.list_leases()

    assert [l.type for l in leases] == ["v4", "v6"]
    assert [l.ip_address for l in leases] == sorted(l.ip_address for l in leases)


def test_release_lease_removes_matching_row_and_keeps_header(agent):
    write_leases(agent, V4_HEADER + V4_ROW)
    result = agent.release_lease("192.168.20.50", "v4")

    assert result["success"] is True
    assert result["ip_address"] == "192.168.20.50"
    assert agent.leases4_path.read_text() == V4_HEADER


def test_release_lease_works_on_positional_file(agent):
    write_leases(agent, V4_HEADERLESS)
    agent.release_lease("192.168.20.50", "v4")

    remaining = agent.leases4_path.read_text()
    assert "192.168.20.50" not in remaining
    assert "192.168.20.51" in remaining


def test_release_lease_404_when_address_unknown(agent):
    write_leases(agent, V4_HEADER + V4_ROW)

    with pytest.raises(HTTPException) as excinfo:
        agent.release_lease("10.9.9.9", "v4")

    assert excinfo.value.status_code == 404


def test_release_lease_404_when_file_missing(agent):
    with pytest.raises(HTTPException) as excinfo:
        agent.release_lease("192.168.20.50", "v4")

    assert excinfo.value.status_code == 404


def test_release_lease_targets_v6_file_by_type(agent):
    write_leases(agent, V6_HEADERLESS, v6=True)
    agent.release_lease("fd00:42:20::50", "v6")

    assert agent.leases6_path.read_text().strip() == ""
    assert not agent.leases4_path.exists()
