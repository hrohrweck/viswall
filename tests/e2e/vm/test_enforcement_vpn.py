"""VM-tier VPN ENFORCEMENT (capability vpn, tier vm).

A REAL WireGuard handshake through the REAL vpn agent API
(``services/vpn-service``, ``VALIDATION_MODE``-free), on one disposable
QEMU/KVM VM:

* the agent's ``POST /vpn/apply`` renders+writes ``/etc/wireguard/client.conf``
  and restarts ``wg-quick@client`` via ``nsenter -t 1 … systemctl`` — in
  the VM systemd IS PID 1, so the exact host-container code path runs;
* the tunnel peer lives in a network namespace (``ip netns add wgpeer``)
  bridged by a veth pair, so BOTH WireGuard ends run in the same guest
  kernel: deterministic, one VM, no second qemu, real UDP, real crypto;
* assertions, packet by packet:
  1. before: ``/vpn/status`` reports ``up: false`` (no tunnel);
  2. after apply + a ping across the tunnel: a real handshake exists
     (``latest_handshake_sec`` small, non-null) and rx/tx counters > 0;
  3. the peer's own ``wg show`` (in the netns) sees the same handshake
     from its side — two independent kernel views of one exchange;
  4. ``POST /vpn/stop`` (agent) → interface gone → ``up: false`` again
     and the tunnel ping dies.

The netns peer is test scaffolding (raw ``ip``/``wg``), never managed by
the agent — the agent owns exactly the client side, as in production.
manifest.yaml marks vpn ``enforcement: true`` for exactly this file.
"""
from __future__ import annotations

import re
import shlex
import time

import pytest

pytestmark = [pytest.mark.vpn, pytest.mark.vm]

PEER_NS = "wgpeer"
PEER_VETH_ROOT = "vpeer0"
PEER_UNDERLAY_IP = "10.99.0.2"    # veth end inside the peer netns
PEER_WG_LISTEN_PORT = 51820
TUNNEL_CLIENT_ADDR = "10.99.1.1/24"  # the agent-managed client interface
TUNNEL_PEER_IP = "10.99.1.2"         # wg0 inside the peer netns
HANDSHAKE_MAX_SEC = 120


def _poll(desc: str, fn, deadline: float = 30.0, interval: float = 1.0):
    """Bounded poll: fn() until truthy or deadline; returns the last value."""
    end = time.monotonic() + deadline
    value = None
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"deadline exceeded waiting for {desc} (last: {value!r})")


def _ping_ok(e2e_vm) -> bool:
    return e2e_vm.sudo(
        f"ping -c 1 -W 2 {TUNNEL_PEER_IP}", check=False
    ).returncode == 0


@pytest.fixture(scope="module")
def vpn_agent(e2e_vm):
    # Deterministic clean slate: any table a previous module left is test
    # scaffolding from this session, not state the vpn agent owns.
    e2e_vm.sudo("nft delete table inet viswall", check=False)
    return e2e_vm.deploy_vpn_agent()


@pytest.fixture(scope="module")
def peer(e2e_vm, vpn_agent) -> dict:
    """A raw WireGuard peer in its own netns, bridged by a veth pair.

    Returns both keypairs: the agent's client side gets the client
    private key (via /vpn/apply), this fixture keeps the peer side.
    """
    client_priv = e2e_vm.sudo("wg genkey").stdout.strip()
    client_pub = e2e_vm.ssh(
        f"printf %s {shlex.quote(client_priv)} | wg pubkey"
    ).stdout.strip()
    peer_priv = e2e_vm.sudo("wg genkey").stdout.strip()
    peer_pub = e2e_vm.ssh(
        f"printf %s {shlex.quote(peer_priv)} | wg pubkey"
    ).stdout.strip()

    setup = " && ".join([
        f"ip netns del {PEER_NS} 2>/dev/null || true",
        f"ip netns add {PEER_NS}",
        f"ip link add {PEER_VETH_ROOT} type veth peer name vpeer1",
        f"ip link set vpeer1 netns {PEER_NS}",
        f"ip addr add 10.99.0.1/30 dev {PEER_VETH_ROOT}",
        f"ip link set {PEER_VETH_ROOT} up",
        f"ip netns exec {PEER_NS} ip addr add {PEER_UNDERLAY_IP}/30 dev vpeer1",
        f"ip netns exec {PEER_NS} ip link set vpeer1 up",
        f"ip netns exec {PEER_NS} ip link set lo up",
        f"ip netns exec {PEER_NS} ip link add wg0 type wireguard",
    ])
    e2e_vm.sudo(setup)
    peer_conf = (
        "[Interface]\n"
        f"ListenPort = {PEER_WG_LISTEN_PORT}\n"
        f"PrivateKey = {peer_priv}\n"
        "\n"
        "[Peer]\n"
        f"PublicKey = {client_pub}\n"
        "AllowedIPs = 10.99.1.1/32\n"
    )
    e2e_vm.ssh(
        f"sudo -n tee /tmp/wg-peer.conf >/dev/null", input_text=peer_conf
    )
    bring_up = " && ".join([
        f"ip netns exec {PEER_NS} wg setconf wg0 /tmp/wg-peer.conf",
        f"ip netns exec {PEER_NS} ip addr add {TUNNEL_PEER_IP}/24 dev wg0",
        f"ip netns exec {PEER_NS} ip link set wg0 up",
        # raw wg (not wg-quick) adds no routes: replies to the client's
        # tunnel IP must route back into wg0 inside the namespace
        f"ip netns exec {PEER_NS} ip route add 10.99.1.1/32 dev wg0",
    ])
    e2e_vm.sudo(bring_up)

    try:
        yield {
            "client_private_key": client_priv,
            "client_public_key": client_pub,
            "peer_public_key": peer_pub,
        }
    finally:
        e2e_vm.sudo(
            f"ip netns del {PEER_NS} 2>/dev/null || true; "
            f"ip link del {PEER_VETH_ROOT} 2>/dev/null || true",
            check=False,
        )


def test_wireguard_apply_bringup_and_handshake(e2e_vm, vpn_agent, peer) -> None:
    # -- 1. before: the agent reports NO tunnel (interface absent) --
    before = vpn_agent.status()
    assert before["up"] is False, f"tunnel already up before apply: {before}"
    print(f"[vpn-vm] before apply: /vpn/status up={before['up']} "
          f"(latest_handshake={before.get('latest_handshake_sec')})")

    # -- 2. apply through the real agent: writes client.conf, restarts
    #       wg-quick@client via nsenter into PID-1 systemd --
    t0 = time.monotonic()
    vpn_agent.apply(
        address=TUNNEL_CLIENT_ADDR,
        endpoint=f"{PEER_UNDERLAY_IP}:{PEER_WG_LISTEN_PORT}",
        peer_public_key=peer["peer_public_key"],
        private_key=peer["client_private_key"],
        allowed_ips=f"{TUNNEL_PEER_IP}/32",
        persistent_keepalive=5,
    )
    apply_secs = time.monotonic() - t0
    print(f"[vpn-vm] /vpn/apply ok in {apply_secs:.1f}s "
          f"(client.conf written, wg-quick@client restarted)")

    # -- 3. force + verify the exchange: ping across the tunnel until a
    #       real handshake exists (bounded), then assert on both ends --
    _poll("first ping across the tunnel", lambda: _ping_ok(e2e_vm),
          deadline=30.0)

    def _status_with_handshake():
        s = vpn_agent.status()
        return s if s["latest_handshake_sec"] is not None else None

    status = _poll(
        "a non-null latest handshake in /vpn/status",
        _status_with_handshake,
        deadline=15.0,
    )
    assert status["up"] is True, f"tunnel not up after apply: {status}"
    handshake = status["latest_handshake_sec"]
    assert handshake is not None and handshake <= HANDSHAKE_MAX_SEC, (
        f"handshake too old or absent: {handshake!r}"
    )
    assert (status["transfer_rx"] or 0) > 0, (
        f"no rx bytes through the tunnel: {status}"
    )
    assert (status["transfer_tx"] or 0) > 0, (
        f"no tx bytes through the tunnel: {status}"
    )
    print(f"[vpn-vm] HANDSHAKE PROVEN: latest_handshake {handshake}s ago, "
          f"rx={status['transfer_rx']}B tx={status['transfer_tx']}B "
          f"(agent /vpn/status)")

    client_dump = e2e_vm.sudo("wg show client").stdout
    assert "latest handshake" in client_dump, client_dump
    m = re.search(r"latest handshake:\s+(.+?)\s+ago", client_dump)
    print(f"[vpn-vm] wg show client (root ns): handshake {m.group(1)} ago\n"
          f"{client_dump.strip()}")

    peer_show = e2e_vm.sudo(f"ip netns exec {PEER_NS} wg show").stdout
    assert "latest handshake" in peer_show, (
        f"peer never saw a handshake: {peer_show}"
    )
    print(f"[vpn-vm] wg show (peer netns {PEER_NS}): both kernel views "
          f"agree on the exchange:\n{peer_show.strip()}")

    ping3 = e2e_vm.sudo(f"ping -c 3 -W 2 {TUNNEL_PEER_IP}", check=False)
    assert ping3.returncode == 0, ping3.stdout + ping3.stderr
    print(f"[vpn-vm] ping -c 3 {TUNNEL_PEER_IP} through the tunnel:\n"
          f"{ping3.stdout.strip().splitlines()[-2]}")

    # -- 4. stop through the agent: tunnel gone, packet path dead --
    vpn_agent.stop()

    def _status_down():
        s = vpn_agent.status()
        return s if s["up"] is False else None

    down = _poll("/vpn/status up=false after stop", _status_down, deadline=15.0)
    assert down["up"] is False
    dead_ping = e2e_vm.sudo(
        f"ping -c 2 -W 2 {TUNNEL_PEER_IP}", check=False
    )
    assert dead_ping.returncode != 0, (
        "tunnel still passes packets after /vpn/stop"
    )
    print(f"[vpn-vm] after /vpn/stop: up=False, ping rc="
          f"{dead_ping.returncode} — the agent-owned lifecycle is the "
          "only thing standing between these two states")
