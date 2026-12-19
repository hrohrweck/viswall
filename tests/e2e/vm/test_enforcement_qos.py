"""VM-tier QoS ENFORCEMENT (capability qos, tier vm).
Real shaping delta on a disposable QEMU/KVM VM: a throughput flow from
the VM (sender) to the host (sink) crosses the VM's default-route
interface egress — the exact queue the agent's TrafficControlManager
installs its root qdisc on.

1. baseline  (no qdisc)              → measured egress rate R0;
2. POST /firewall/apply with a ``qos`` payload (htb, 2000 kbit, one
   class) through the REAL agent API (VALIDATION_MODE=0) → measured
   egress rate R1 with the shaper live;
3. assertion: R1 < R0/5 — the shaped rate is at least 5x below baseline
   (a deliberately wide margin: slirp's unshaped rate is tens of Mbit/s,
   the shaper caps at 2 Mbit/s, so the honest ratio is far larger; only
   a broken shaper could miss 5x). Absolute rate floors are avoided on
   the shaped side on purpose — slow CI hosts only shrink the ratio
   denominator, they do not fake a pass;
4. `tc` evidence: root htb qdisc present + class/qdisc counters carry
   the transferred bytes (via the agent's /qos/stats/eth0);
5. POST /qos/clear removes the root qdisc again (the agent's own
   endpoint — also proves clear works).

Rate measurement is duration-based (send for N seconds, count received
bytes at the sink) so both runs finish in bounded time whatever the
rates are. manifest.yaml marks qos ``enforcement: true`` for this file.
"""
from __future__ import annotations

import re
import socket
import threading
import time

import pytest

from vm_factory import mgmt_meter_rule

pytestmark = [pytest.mark.qos, pytest.mark.vm]

SHAPE_KBIT = 2000  # the htb class ceiling the agent applies
BASELINE_SECS = 3.0
SHAPED_SECS = 6.0
RATIO_MARGIN = 5  # shaped must be at least this many times below baseline

SENDER_SCRIPT = """\
import socket, sys, time
host, port, seconds = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
s = socket.create_connection((host, port), timeout=15)
s.settimeout(30)
chunk = b"\\0" * 65536
end = time.monotonic() + seconds
sent = 0
while time.monotonic() < end:
    try:
        s.sendall(chunk)
    except OSError:
        break
    sent += len(chunk)
s.close()
print(f"SENT {sent}")
"""


def _measure(e2e_vm, seconds: float) -> float:
    """One timed transfer VM→host; returns the sink-measured Mbit/s."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    result: dict = {}

    def reader() -> None:
        conn, _ = srv.accept()
        conn.settimeout(10)
        total = 0
        t0 = time.monotonic()
        while True:
            try:
                data = conn.recv(1 << 20)
            except socket.timeout:
                break
            if not data:
                break
            total += len(data)
        result["bytes"] = total
        result["elapsed"] = time.monotonic() - t0
        conn.close()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    # 10.0.2.2 is the slirp gateway: the guest's route to the host
    proc = e2e_vm.ssh(
        f"python3 /tmp/vw-send.py 10.0.2.2 {port} {seconds}",
        timeout=seconds + 90,
    )
    assert proc.returncode == 0, f"sender failed: {proc.stderr.strip()}"
    thread.join(timeout=30)
    srv.close()
    assert "bytes" in result, "sink never saw a connection (or timed out)"
    rate_mbit = result["bytes"] * 8 / result["elapsed"] / 1e6
    print(f"[qos-vm] transfer: {result['bytes'] / 1e6:.2f} MB in "
          f"{result['elapsed']:.1f}s = {rate_mbit:.2f} Mbit/s "
          f"(sender reported {proc.stdout.strip()})")
    return rate_mbit


def _qdisc(e2e_vm, iface: str) -> str:
    return e2e_vm.sudo(f"tc qdisc show dev {iface}").stdout


@pytest.fixture(scope="module")
def agent(e2e_vm):
    return e2e_vm.deploy_firewall_agent()


@pytest.fixture(scope="module")
def iface(e2e_vm) -> str:
    """The VM's default-route interface — the one all VM→host egress uses
    (noble names it enp*/ens*, never eth0)."""
    out = e2e_vm.ssh("ip -o -4 route show default").stdout
    match = re.search(r"dev (\S+)", out)
    assert match, f"no default route in the VM: {out!r}"
    return match.group(1)


@pytest.fixture(scope="module")
def sender(e2e_vm):
    e2e_vm.ssh("cat > /tmp/vw-send.py", input_text=SENDER_SCRIPT)
    return "/tmp/vw-send.py"


def test_htb_class_limits_egress_throughput(e2e_vm, agent, iface, sender) -> None:
    # -- 1. baseline: no root qdisc, measure the unshaped rate --
    before_qdisc = _qdisc(e2e_vm, iface)
    rate_unshaped = _measure(e2e_vm, BASELINE_SECS)
    assert rate_unshaped > 4.0, (
        f"unshaped slirp rate implausibly low ({rate_unshaped:.2f} Mbit/s) "
        "— refusing to build a ratio on a broken baseline"
    )
    print(f"[qos-vm] qdisc before apply: {before_qdisc.strip()!r}")

    # -- 2. apply the shaper through the real agent (/firewall/apply) --
    qos_policy = {
        "interface": iface,
        "algorithm": "htb",
        "download_kbps": SHAPE_KBIT,
        "upload_kbps": SHAPE_KBIT,
        "classes": [
            {
                "name": "e2e-shape",
                "priority": 1,
                "min_rate_kbps": SHAPE_KBIT,
                "max_rate_kbps": SHAPE_KBIT,
                "match_ports": [],
                "match_protocol": "any",
            }
        ],
    }
    agent.apply_ruleset([mgmt_meter_rule()], qos=[qos_policy])  # asserts applied/errors==[]
    after_qdisc = _qdisc(e2e_vm, iface)
    assert "htb" in after_qdisc and "root" in after_qdisc, (
        f"no root htb qdisc after apply: {after_qdisc!r}"
    )
    print(f"[qos-vm] qdisc after apply: {after_qdisc.strip()!r}")

    # -- 3. shaped run: the same flow now crosses the 2000 kbit class --
    rate_shaped = _measure(e2e_vm, SHAPED_SECS)
    ratio = rate_unshaped / rate_shaped
    assert rate_shaped * RATIO_MARGIN < rate_unshaped, (
        f"shaping did not bite: unshaped {rate_unshaped:.2f} Mbit/s vs "
        f"shaped {rate_shaped:.2f} Mbit/s (ratio {ratio:.1f}x, needed "
        f"{RATIO_MARGIN}x; htb class ceiling {SHAPE_KBIT} kbit)"
    )
    print(f"[qos-vm] SHAPING PROVEN: {rate_unshaped:.2f} Mbit/s -> "
          f"{rate_shaped:.2f} Mbit/s with htb {SHAPE_KBIT} kbit "
          f"({ratio:.0f}x below baseline)")

    # -- 4. tc class/qdisc counters carry the transferred bytes --
    stats = agent.call("GET", f"/qos/stats/{iface}")
    sent_bytes = [int(m) for m in re.findall(r"Sent (\d+) bytes", stats["stats"]["raw"])]
    assert sent_bytes and max(sent_bytes) > 0, (
        f"tc -s shows no transferred bytes under the agent qdiscs: {stats}"
    )
    print(f"[qos-vm] tc -s counters (via agent /qos/stats/{iface}): "
          f"max Sent {max(sent_bytes)} bytes; queues={stats['stats']['queues']}")

    # -- 5. /qos/clear removes the root qdisc again --
    resp = agent.call("POST", "/qos/clear", {"interface": iface})
    assert resp.get("success") is True, f"qos clear failed: {resp}"
    cleared = _qdisc(e2e_vm, iface)
    assert "htb" not in cleared, f"htb survived /qos/clear: {cleared!r}"
    print(f"[qos-vm] after /qos/clear: {cleared.strip()!r}")
