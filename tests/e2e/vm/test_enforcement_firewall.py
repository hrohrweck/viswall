"""VM-tier firewall ENFORCEMENT (capability firewall, tier vm).

Real packet-level assertion on a disposable QEMU/KVM VM: the flow
host-curl → hostfwd → in-VM http.server on guest port 41020 changes with
the rule set applied through the REAL firewall agent API
(``POST /firewall/apply`` with ``VALIDATION_MODE=0``):

1. accept rule for 41020  → curl answers HTTP 200 (allowed flow);
2. drop rule for 41020    → curl runs out its --max-time with no byte
   received (silently dropped, not RST) while SSH stays alive — the VM
   is reachable, only that flow is blocked;
3. accept rule again      → HTTP 200 (the change propagates live).

Each apply REPLACES ``table inet viswall`` wholesale, so the accept-rule
absence in step 2 is asserted from the rendered table too. This is the
enforcement the contract tier cannot make (its agent runs render-only);
manifest.yaml marks firewall ``enforcement: true`` for exactly this file.

Needs /dev/kvm + the cached cloud image (vm_factory preflight) — fail
loud, never skip. One VM per session (vm/conftest.py:e2e_vm).
"""
from __future__ import annotations

import subprocess
import time

import pytest

from vm_factory import mgmt_meter_rule

pytestmark = [pytest.mark.firewall, pytest.mark.vm]

RULE_PORT = 41020  # forwarded guest port (vm/conftest.py)
RULE_NAME_ACCEPT = "e2e-vm-fw-accept"
RULE_NAME_DROP = "e2e-vm-fw-drop"


def host_curl(port: int, max_time: float = 4.0) -> tuple[int, str, str]:
    """Curl the VM through a hostfwd port: (rc, http_code, body)."""
    proc = subprocess.run(
        ["curl", "-sS", "--max-time", str(int(max_time)),
         "-w", "\n%{http_code}", f"http://127.0.0.1:{port}/"],
        capture_output=True, text=True, check=False,
    )
    lines = (proc.stdout or "").rsplit("\n", 1)
    code = lines[1].strip() if len(lines) == 2 else ""
    return proc.returncode, code, lines[0]


def gw_rule(rule_id: int, name: str, action: str, port: int) -> dict:
    """One rule in the gateway row contract POST /firewall/apply expects."""
    return {
        "id": rule_id,
        "name": name,
        "action": action,
        "service_protocol": "tcp",
        "service_ports": str(port),
        "log_enabled": True,
        "order_index": 10,
    }


@pytest.fixture(scope="module")
def agent(e2e_vm):
    return e2e_vm.deploy_firewall_agent()


@pytest.fixture(scope="module")
def http_server(e2e_vm):
    """The in-VM probe target on RULE_PORT, reachable through hostfwd."""
    e2e_vm.sudo(
        f"nohup python3 -m http.server {RULE_PORT} "
        f"--directory /opt/e2e-probe >/dev/null 2>&1 &"
    )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        proc = e2e_vm.ssh(
            f"curl -s -o /dev/null -w %{{http_code}} http://127.0.0.1:{RULE_PORT}/",
            check=False,
        )
        if proc.stdout.strip() == "200":
            break
        time.sleep(1.0)
    else:
        pytest.fail(f"in-VM http.server on {RULE_PORT} never answered")
    try:
        yield RULE_PORT
    finally:
        e2e_vm.sudo(
            f"pkill -f 'http.server {RULE_PORT}' || true", check=False
        )


def test_rule_action_controls_the_packet_flow(e2e_vm, agent, http_server) -> None:
    host_port = e2e_vm.host_port(RULE_PORT)

    # -- 1. accept rule → the flow is allowed (HTTP 200 through hostfwd) --
    t0 = time.monotonic()
    agent.apply_ruleset([mgmt_meter_rule(),
                         gw_rule(101, RULE_NAME_ACCEPT, "accept", RULE_PORT)])
    rc, code, body = host_curl(host_port)
    allowed_secs = time.monotonic() - t0
    table = agent.nft_table()
    assert rc == 0 and code == "200", (
        f"accept rule did not allow the flow: rc={rc} code={code!r} "
        f"body={body!r}"
    )
    assert RULE_NAME_ACCEPT in table
    print(f"[firewall-vm] accept rule: HTTP {code} in {allowed_secs:.1f}s "
          f"(body {body.strip()!r}); rule rendered in table "
          f"({len(table)} bytes)")

    # -- 2. drop rule → the SAME flow is silently dropped, VM still alive --
    agent.apply_ruleset([mgmt_meter_rule(),
                         gw_rule(102, RULE_NAME_DROP, "drop", RULE_PORT)])
    t0 = time.monotonic()
    rc, code, _ = host_curl(host_port)
    blocked_secs = time.monotonic() - t0
    ssh_alive = e2e_vm.ssh("true", check=False)
    table = agent.nft_table()
    assert rc != 0, f"drop rule did not block the flow: rc={rc} code={code!r}"
    assert blocked_secs >= 2.0, (
        f"curl failed after {blocked_secs:.1f}s — too fast for a silent "
        "drop (that would be an RST/refused, i.e. NOT the rule at work)"
    )
    assert ssh_alive.returncode == 0, "SSH died — the VM itself broke, not the flow"
    assert RULE_NAME_DROP in table and RULE_NAME_ACCEPT not in table, (
        "table did not swap wholesale to the drop ruleset"
    )
    print(f"[firewall-vm] drop rule: curl blocked for {blocked_secs:.1f}s "
          f"(rc={rc}, silent drop — no RST), SSH still alive; accept rule "
          "gone from the table")

    # -- 3. accept rule again → the flow recovers (change propagates live) --
    agent.apply_ruleset([mgmt_meter_rule(),
                         gw_rule(103, RULE_NAME_ACCEPT, "accept", RULE_PORT)])
    rc, code, _ = host_curl(host_port)
    assert rc == 0 and code == "200", (
        f"re-applying the accept rule did not restore the flow: rc={rc}"
    )
    print(f"[firewall-vm] accept rule again: HTTP {code} — flow restored")
