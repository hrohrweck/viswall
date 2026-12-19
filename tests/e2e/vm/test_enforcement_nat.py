"""VM-tier NAT ENFORCEMENT (capability nat, tier vm).

Real translation evidence on a disposable QEMU/KVM VM, kept deterministic
inside ONE VM (no second interface or peer needed):

* guest port 41030 (FRONT) is hostfwd'd but NOTHING listens on it;
* an http.server listens on guest port 41031 (TARGET), NOT forwarded;
* the only input accept is for TARGET — so a packet can only be served
  if its destination port was rewritten.

Sequence through the REAL agent API (``POST /firewall/apply`` with
``nat_rules``, ``VALIDATION_MODE=0``):

1. accept(TARGET) only        → curl FRONT: silently dropped (input
   policy drop — the front port is not accepted and nothing translates);
2. + DNAT FRONT → VM_IP:TARGET → curl FRONT: HTTP 200 with the probe
   body — the 200 is ONLY reachable through the dnat rewrite, proving
   the translation happened in the guest's prerouting nat chain;
3. DNAT FRONT → VM_IP:WRONG (nothing there) → blocked again — the
   translation target is what carries the flow, not the rule's presence.

The DNAT payload mirrors the gateway NATRule row contract
(``type/service_protocol/service_ports/to_destination``) rendered by
``_convert_nat_rule_to_nft`` into ``prerouting`` (priority -110).
manifest.yaml marks nat ``enforcement: true`` for exactly this file.
"""
from __future__ import annotations

import json
import re
import subprocess
import time

import pytest

from vm_factory import mgmt_meter_rule

pytestmark = [pytest.mark.nat, pytest.mark.vm]

FRONT_PORT = 41030   # forwarded guest port (vm/conftest.py); nothing listens
TARGET_PORT = 41031  # in-VM http.server; the DNAT destination
WRONG_PORT = 41029   # a dead DNAT target (nothing listens, not accepted)
ACCEPT_NAME = "e2e-nat-accept"


def default_route_iface(e2e_vm) -> str:
    """The VM's default-route interface (noble names it enp*/ens*, not eth0)."""
    out = e2e_vm.ssh("ip -o -4 route show default").stdout
    match = re.search(r"dev (\S+)", out)
    assert match, f"no default route in the VM: {out!r}"
    return match.group(1)


def host_curl(port: int, max_time: float = 4.0) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["curl", "-sS", "--max-time", str(int(max_time)),
         "-w", "\n%{http_code}", f"http://127.0.0.1:{port}/"],
        capture_output=True, text=True, check=False,
    )
    lines = (proc.stdout or "").rsplit("\n", 1)
    code = lines[1].strip() if len(lines) == 2 else ""
    return proc.returncode, code, lines[0]


def accept_rule(port: int) -> dict:
    return {
        "id": 201,
        "name": ACCEPT_NAME,
        "action": "accept",
        "service_protocol": "tcp",
        "service_ports": str(port),
        "log_enabled": False,
        "order_index": 10,
    }


def dnat_rule(front: int, target_ip: str, target_port: int) -> dict:
    """One gateway NATRule row in the contract _nat_from_payload expects."""
    return {
        "id": 1,
        "name": "e2e-vm-dnat",
        "type": "dnat",
        "service_protocol": "tcp",
        "service_ports": str(front),
        "to_destination": f"{target_ip}:{target_port}",
    }


@pytest.fixture(scope="module")
def agent(e2e_vm):
    return e2e_vm.deploy_firewall_agent()


@pytest.fixture(scope="module")
def vm_ip(e2e_vm) -> str:
    """The VM's primary address (slirp hands out 10.0.2.15) — the DNAT target."""
    iface = default_route_iface(e2e_vm)
    proc = e2e_vm.ssh(f"ip -4 -j addr show dev {iface}")
    info = json.loads(proc.stdout)[0]["addr_info"][0]
    ip = info["local"]
    assert ip, f"no IPv4 on {iface}"
    return ip


@pytest.fixture(scope="module")
def target_server(e2e_vm):
    e2e_vm.sudo(
        f"nohup python3 -m http.server {TARGET_PORT} "
        f"--directory /opt/e2e-probe >/dev/null 2>&1 &"
    )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        proc = e2e_vm.ssh(
            "curl -s -o /dev/null -w %{http_code} "
            f"http://127.0.0.1:{TARGET_PORT}/",
            check=False,
        )
        if proc.stdout.strip() == "200":
            break
        time.sleep(1.0)
    else:
        pytest.fail(f"in-VM http.server on {TARGET_PORT} never answered")
    try:
        yield TARGET_PORT
    finally:
        e2e_vm.sudo(
            f"pkill -f 'http.server {TARGET_PORT}' || true", check=False
        )


def _dnat_lines(table: str) -> list[str]:
    """The table's rendered dnat statements (nft normalizes inet-family
    NAT to ``dnat ip to …``, so match statements, not fixed strings)."""
    return [line.strip() for line in table.splitlines() if "dnat" in line]


def test_dnat_rule_translates_the_destination_port(
    e2e_vm, agent, vm_ip, target_server
) -> None:
    front = e2e_vm.host_port(FRONT_PORT)

    # -- 1. no NAT: packets to FRONT are dropped (nothing listens, no
    #       accept for FRONT) — the baseline the translation must beat --
    agent.apply_ruleset([mgmt_meter_rule(), accept_rule(TARGET_PORT)])
    t0 = time.monotonic()
    rc, code, _ = host_curl(front)
    before_secs = time.monotonic() - t0
    assert rc != 0, f"front port answered without any NAT rule: {code!r}"
    print(f"[nat-vm] before: curl to front {FRONT_PORT} blocked after "
          f"{before_secs:.1f}s (rc={rc}, input policy drop — no "
          "translation)")

    # -- 2. DNAT front → vm_ip:target: HTTP 200 proves the rewrite --
    agent.apply_ruleset(
        [mgmt_meter_rule(), accept_rule(TARGET_PORT)],
        nat_rules=[dnat_rule(FRONT_PORT, vm_ip, TARGET_PORT)],
    )
    t0 = time.monotonic()
    rc, code, body = host_curl(front)
    dnat_secs = time.monotonic() - t0
    table = agent.nft_table()
    assert rc == 0 and code == "200", (
        f"DNAT did not carry the flow: rc={rc} code={code!r} body={body!r}"
    )
    assert "viswall-e2e-probe-ok" in body, f"wrong body: {body!r}"
    assert any(f"{vm_ip}:{TARGET_PORT}" in ln for ln in _dnat_lines(table)), (
        f"rendered table does not carry the dnat statement: "
        f"{_dnat_lines(table)}"
    )
    print(f"[nat-vm] DNAT {FRONT_PORT} -> {vm_ip}:{TARGET_PORT}: HTTP 200 "
          f"in {dnat_secs:.1f}s (body {body.strip()!r}) — served by the "
          f"listener on {TARGET_PORT}, which is only reachable through "
          f"the translation; rendered: {_dnat_lines(table)}")

    # -- 3. wrong target: same rule shape, dead destination → blocked --
    agent.apply_ruleset(
        [mgmt_meter_rule(), accept_rule(TARGET_PORT)],
        nat_rules=[dnat_rule(FRONT_PORT, vm_ip, WRONG_PORT)],
    )
    t0 = time.monotonic()
    rc, code, _ = host_curl(front)
    wrong_secs = time.monotonic() - t0
    table = agent.nft_table()
    assert rc != 0, (
        f"DNAT to a dead target must not answer: rc={rc} code={code!r}"
    )
    assert any(f"{vm_ip}:{WRONG_PORT}" in ln for ln in _dnat_lines(table))
    print(f"[nat-vm] DNAT to wrong target {vm_ip}:{WRONG_PORT}: blocked "
          f"after {wrong_secs:.1f}s (rc={rc}) — the translation target, "
          "not the rule's presence, carries the flow; rendered: "
          f"{_dnat_lines(table)}")
