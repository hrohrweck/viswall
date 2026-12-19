"""Kea config rendering for v4/v6 subnets, pools, reservations, HA hooks."""
from __future__ import annotations

import pytest

from conftest import server_payload, v4_subnet, v6_subnet


def test_render_v4_builds_expected_config(agent):
    config = agent.render_dhcp4_config(server_payload([v4_subnet()]))
    dhcp4 = config["Dhcp4"]

    assert [s["subnet"] for s in dhcp4["subnet4"]] == ["192.168.20.0/24"]
    subnet = dhcp4["subnet4"][0]
    assert subnet["id"] == 1
    assert subnet["interface"] == "eth0"
    assert subnet["valid-lifetime"] == 3600
    assert subnet["min-valid-lifetime"] == 300
    assert subnet["max-valid-lifetime"] == 7200
    assert subnet["pools"] == [{"pool": "192.168.20.100 - 192.168.20.200"}]
    assert "relay" not in subnet or subnet["relay"] == {"ip-addresses": []}


def test_render_v4_options_include_infra_and_custom_v4_only(agent):
    subnet = v4_subnet(
        options=[
            *v4_subnet().options,
            __import__("dhcp_agent").DHCPOptionPayload(
                id=2, option_code=7, option_name="log-servers", option_value="10.0.0.9", type="v6"
            ),
        ]
    )
    config = agent.render_dhcp4_config(server_payload([subnet]))
    options = {o["name"]: o for o in config["Dhcp4"]["subnet4"][0]["option-data"]}

    assert options["routers"]["data"] == "192.168.20.1"
    assert options["domain-name-servers"]["data"] == "192.168.20.1"
    assert options["domain-name"]["data"] == "lan.example"
    assert options["ntp-servers"]["data"] == "192.168.20.1"
    assert options["time-servers"] == {"name": "time-servers", "code": 42, "data": "192.168.20.1"}
    assert "log-servers" not in options  # v6-tagged custom option must not leak into v4


def test_render_v4_skips_disabled_pools_and_reservations(agent):
    subnet = v4_subnet(
        pools=[
            *v4_subnet().pools,
            __import__("dhcp_agent").DHCPPoolPayload(
                id=9,
                start_address="192.168.20.201",
                end_address="192.168.20.250",
                enabled=False,
            ),
        ],
        reservations=[
            *v4_subnet().reservations,
            __import__("dhcp_agent").DHCPReservationPayload(
                id=9, ip_address="192.168.20.51", hw_address="aa:bb:cc:dd:ee:00", enabled=False
            ),
        ],
    )
    subnet4 = agent.render_dhcp4_config(server_payload([subnet]))["Dhcp4"]["subnet4"][0]

    assert [p["pool"] for p in subnet4["pools"]] == ["192.168.20.100 - 192.168.20.200"]
    assert [r["ip-address"] for r in subnet4["reservations"]] == ["192.168.20.50"]
    assert subnet4["reservations"][0]["hostname"] == "printer"


def test_render_v4_skips_disabled_subnets_and_non_v4_subnets(agent):
    subnets = [
        v4_subnet(),
        v4_subnet(id=3, name="off", enabled=False),
        v6_subnet(),
    ]
    config = agent.render_dhcp4_config(server_payload(subnets))

    assert [s["id"] for s in config["Dhcp4"]["subnet4"]] == [1]


def test_render_v4_interfaces_default_to_wildcard(agent):
    subnet = v4_subnet(interface=None)
    config = agent.render_dhcp4_config(server_payload([subnet]))

    assert config["Dhcp4"]["interfaces-config"]["interfaces"] == ["*"]


def test_render_v4_collects_sorted_unique_interfaces(agent):
    subnets = [
        v4_subnet(interface="eth1"),
        v4_subnet(id=2, name="dmz", subnet="10.0.30.0/24", interface="eth0"),
        v4_subnet(id=3, name="lan2", subnet="192.168.21.0/24", interface="eth1"),
    ]
    config = agent.render_dhcp4_config(server_payload(subnets))

    assert config["Dhcp4"]["interfaces-config"]["interfaces"] == ["eth0", "eth1"]


def test_render_v6_reservations_use_duid_and_prefix_list(agent):
    subnet6 = v6_subnet()
    subnet6 = subnet6.model_copy(
        update={
            "reservations": [
                __import__("dhcp_agent").DHCPReservationPayload(
                    id=2,
                    hostname="nas6",
                    ip_address="fd00:42:20::50",
                    hw_address="00:11:22:33:44:55:66:77",
                    type="v6",
                )
            ]
        }
    )
    subnet6_entry = agent.render_dhcp6_config(server_payload([subnet6]))["Dhcp6"]["subnet6"][0]

    assert subnet6_entry["reservations"] == [
        {
            "duid": "00:11:22:33:44:55:66:77",
            "ip-addresses": ["fd00:42:20::50"],
            "hostname": "nas6",
        }
    ]


def test_render_v6_options_use_v6_option_names(agent):
    subnet6 = v6_subnet()
    config = agent.render_dhcp6_config(server_payload([subnet6]))
    options = {o["name"]: o["data"] for o in config["Dhcp6"]["subnet6"][0]["option-data"]}

    assert options["dns-servers"] == "fd00:42:20::1"
    assert options["domain-search"] == "lan.example"
    assert options["sntp-servers"] == "fd00:42:20::1"


def test_render_v6_skips_non_v6_subnets_and_disabled(agent):
    subnets = [v6_subnet(), v4_subnet(), v6_subnet(id=5, name="off6", enabled=False)]
    config = agent.render_dhcp6_config(server_payload(subnets))

    assert [s["id"] for s in config["Dhcp6"]["subnet6"]] == [2]


def test_pd_pools_absent_for_invalid_delegation(agent):
    # delegated prefix must be longer than the subnet prefix; /60 out of /64 is invalid
    config = agent.render_dhcp6_config(
        server_payload(
            [v6_subnet(subnet="fd00:42:20::/64", delegated_prefix_length=60)]
        )
    )

    assert "pd-pools" not in config["Dhcp6"]["subnet6"][0]


def test_pd_pools_absent_without_delegated_prefix_length(agent):
    config = agent.render_dhcp6_config(
        server_payload([v6_subnet(delegated_prefix_length=None)])
    )

    assert "pd-pools" not in config["Dhcp6"]["subnet6"][0]


def test_v4_subnet_passed_to_v6_renderer_is_not_rendered(agent):
    config = agent.render_dhcp6_config(server_payload([v4_subnet()]))

    assert config["Dhcp6"]["subnet6"] == []


def test_pd_pools_present_when_delegated_len_ge_prefixlen(agent):
    # /48 subnet delegating /60 prefixes: 60 >= 48 -> pd-pool rendered
    config = agent.render_dhcp6_config(
        server_payload([v6_subnet(subnet="fd00:42:20::/48", delegated_prefix_length=60)])
    )

    assert config["Dhcp6"]["subnet6"][0]["pd-pools"] == [
        {"prefix": "fd00:42:20::", "prefix-len": 48, "delegated-len": 60}
    ]


def test_ha_hooks_absent_without_ha_or_peer(agent):
    payload = server_payload([v4_subnet()], ha_enabled=False, ha_peer_address="10.0.0.9")
    assert agent.render_dhcp4_config(payload)["Dhcp4"]["hooks-libraries"] == []

    payload = server_payload([v4_subnet()], ha_enabled=True, ha_peer_address=None)
    assert agent.render_dhcp4_config(payload)["Dhcp4"]["hooks-libraries"] == []


def test_ha_hooks_rendered_primary_and_standby_peers(agent):
    payload = server_payload(
        [v4_subnet()],
        ha_enabled=True,
        ha_mode="hot-standby",
        ha_peer_address="10.0.0.9",
        kea_ctrl_agent_address="127.0.0.1",
        kea_ctrl_agent_port=8000,
    )
    hooks = agent.render_dhcp4_config(payload)["Dhcp4"]["hooks-libraries"]

    assert len(hooks) == 1
    ha = hooks[0]
    assert ha["library"].endswith("libdhcp_ha.so")
    params = ha["parameters"]["high-availability"][0]
    assert params["this-server-name"] == "viswall-dhcp"
    assert params["mode"] == "hot-standby"
    assert params["peers"] == [
        {"name": "viswall-dhcp", "url": "http://127.0.0.1:8000/", "role": "primary"},
        {"name": "viswall-dhcp-peer", "url": "http://10.0.0.9:8000/", "role": "standby"},
    ]
