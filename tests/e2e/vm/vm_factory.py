#!/usr/bin/env python3
# allow: SIZE_OK — one VM lifecycle state machine (run dir, qemu pid, claimed
# ports, ssh identity, tracked ruleset) shared by every phase: create, boot,
# deploy, snapshot, rollback and destroy are states of the same per-run story,
# not independently reusable decisions.
"""T15 — reusable per-run QEMU/KVM VM factory for the viswall E2E suite.

Stdlib-only (host side, Python 3.10+). Boots a disposable Ubuntu noble VM
(own kernel, systemd as PID 1, its own netfilter) from the cached cloud
image exactly the way the T14 boundary proof proved
(tests/e2e/vm/boundary_proof.py — that file stays standalone on purpose:
it is the frozen evidence artifact of the proof; this module is the
reusable machinery the vm-tier pytest tests (T16) will build on):

  factory = VmFactory(memory_mib=1536, smp=1)     # Jenkins-sized
  with factory.create() as vm:                    # context manager
      vm.wait_ready()                             # bounded SSH + probe poll
      agent = vm.deploy_firewall_agent()          # real services/firewall-service
      agent.apply_ruleset(rules=[...])            # POST /firewall/apply
      text = agent.nft_table()                    # `nft list table inet viswall`
      vpn = vm.deploy_vpn_agent()                 # real services/vpn-service (T16)
      vpn.apply(address=..., endpoint=..., ...)   # POST /vpn/apply (wg-quick@client)
      vm.snapshot("base")                         # disk snapshot + state capture
      ... mutate ...
      vm.rollback("base")                         # byte-identical table restored
  # __exit__ -> destroy(): zero qemu processes, run dir removed

Host-port claiming (the T14 TOCTOU fix — three layers):
1. Candidates come from an ephemeral ``bind(:0)``; the exact candidate is
   then re-bound as a LISTENING socket and held until just before qemu
   starts, so in-process concurrent claims collide with a held port and
   re-pick (``VmFactory`` also guards its claimed set with a lock).
2. qemu binds the hostfwd ports before it daemonizes, so a port lost to
   another process between our close and qemu's bind makes qemu exit
   non-zero ("Could not set up host forwarding … Address already in
   use"); the start loop retries with fresh ports (up to 5 attempts).
3. After a successful start each port is verified OWNED by this VM's
   qemu pid by matching the LISTEN socket inode in /proc/net/tcp
   against /proc/<qemu_pid>/fd — a port bound by anyone else kills our
   qemu and retries with fresh ports.

Snapshot/rollback semantics (documented, honest):
- ``snapshot(name)``: cleanly powers the guest off, takes a
  ``qemu-img snapshot -c`` on the per-run qcow2 overlay, restarts qemu on
  the SAME overlay+seed, waits for SSH (+ agent if deployed), and records
  the ``nft list table inet viswall`` text plus the last ruleset applied
  through the agent helper.
- ``rollback(name)``: powers off, applies the snapshot (``-a``), restarts
  the VM, and — because the netfilter table is KERNEL RUNTIME STATE a
  reboot discards and the agent does not re-apply on boot — re-applies the
  recorded ruleset through the real agent API. The renderer is
  deterministic (same payload → byte-identical table, verified by the
  T14 evidence dumps), so ``rollback`` asserts the table equals the
  snapshot-time text byte for byte and fails loudly otherwise. The disk
  revert itself is real: anything written to the overlay after the
  snapshot is gone after the rollback.

Teardown guarantee: ``destroy()`` (idempotent, also run by ``__exit__``)
sends SIGTERM → bounded 20 s wait → SIGKILL → bounded 10 s wait to the
qemu pid, asserts no ``qemu-system`` process references the run id,
removes the whole per-run dir (overlay, seed ISO, ssh keys, serial log,
pidfile) and keeps only the cached base image and whatever evidence the
caller wrote elsewhere. ``keep_on_failure=True`` preserves the run dir
for diagnostics while still killing the VM (as T14 did).

Paths: the base image caches at ``~/.cache/viswall-e2e/vm/`` (downloaded
once, never committed). Per-run dirs live under ``work_root``, which
defaults to ``$E2E_RUN_DIR/vm`` when the runner exported it, else under
the gitignored ``tests/e2e/runs/``, else a ``tempfile.mkdtemp`` — never
inside tracked paths.

CLI (debugging surface):
  vm_factory.py preflight                     # tools + KVM + cached image
  vm_factory.py boot [--keep] [--memory N] [--smp N] [--extra-port GUEST]
                                              # one VM up, prints how to reach
                                              # it, destroys unless --keep

This is deliberately NOT a pytest module: it must stay importable and
collectable without KVM; the offline selection stays
``-m "not container and not vm"`` (see tests/e2e/README.md).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_IMAGE_URL = (
    "https://cloud-images.ubuntu.com/noble/current/"
    "noble-server-cloudimg-amd64.img"
)
BASE_IMAGE_NAME = "noble-server-cloudimg-amd64.img"
AGENT_PORT = 8081  # agent default (FIREWALL_AGENT_PORT); VM loopback only
VPN_AGENT_PORT = 8083  # vpn agent default (VPN_AGENT_PORT); VM loopback only
AGENT_DEPS = "fastapi uvicorn pydantic"  # both agents' Dockerfile pip line
VM_USER = "e2e"
#: Guest ports the agent's renderer always accepts or meters (see
#: NFTablesManager._MGMT_ACCEPTS / METER_SPECS). Probe/extra ports are
#: picked outside this set so a test rule is the only thing that can
#: block them.
ALWAYS_OPEN_GUEST_PORTS = frozenset(
    {22, 25, 53, 80, 110, 143, 443, 993, 995, 51820, 8081,
     21114, 21115, 21116, 21117, 21118, 21119}
)
REQUIRED_TOOLS = (
    "qemu-system-x86_64", "qemu-img", "cloud-localds",
    "ssh", "ssh-keygen", "curl", "tar", "pgrep",
)
QEMU_START_ATTEMPTS = 5
_CLAIM_BIND_ATTEMPTS = 20


class VmFactoryError(RuntimeError):
    """A factory assertion failed, or required infrastructure is missing."""


def _sh(
    argv: Sequence[str],
    *,
    timeout: float = 120,
    check: bool = True,
    cwd: Optional[Path] = None,
    input_text: Optional[str] = None,
) -> subprocess.CompletedProcess:
    """Run one host command; capture output; raise VmFactoryError on failure."""
    try:
        proc = subprocess.run(
            list(argv), cwd=cwd, input=input_text, text=True,
            capture_output=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise VmFactoryError(
            f"command timed out after {timeout}s: {shlex.join(list(argv))}"
        ) from exc
    except FileNotFoundError as exc:
        raise VmFactoryError(f"required tool not found: {argv[0]}") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise VmFactoryError(
            f"command failed (rc={proc.returncode}): {shlex.join(list(argv))}\n{detail}"
        )
    return proc


def _wait_for(
    desc: str,
    deadline: float,
    attempt: Callable[[], Tuple[bool, str]],
    interval: float = 3.0,
) -> str:
    """Bounded poll: call attempt() until (True, detail) or the deadline."""
    last = "no attempt recorded"
    while True:
        ok, last = attempt()
        if ok:
            return last
        if time.monotonic() >= deadline:
            raise VmFactoryError(
                f"deadline exceeded while waiting for {desc} (last: {last})"
            )
        time.sleep(interval)


def _port_owned_by(port: int, pid: int) -> bool:
    """True when the LISTEN socket for ``port`` belongs to ``pid``.

    /proc/net/tcp lists every IPv4 listener with its inode; a socket is
    the process's exactly when that inode appears under /proc/<pid>/fd.
    Pure stdlib, no ss dependency.
    """
    wanted = f":{port:04X}"
    try:
        lines = Path("/proc/net/tcp").read_text().splitlines()[1:]
    except OSError:
        return False
    inode: Optional[str] = None
    for line in lines:
        fields = line.split()
        if len(fields) > 9 and fields[1].endswith(wanted) and fields[3] == "0A":
            inode = fields[9]
            break
    if inode is None:
        return False
    fd_dir = f"/proc/{pid}/fd"
    try:
        names = os.listdir(fd_dir)
    except OSError:
        return False
    for fd in names:
        try:
            if os.readlink(f"{fd_dir}/{fd}") == f"socket:[{inode}]":
                return True
        except OSError:
            continue
    return False


def _leftover_qemu(run_id: str) -> list[str]:
    proc = subprocess.run(
        ["pgrep", "-af", "qemu-system"], capture_output=True, text=True,
        check=False,
    )
    return [line for line in proc.stdout.splitlines() if run_id in line]


def _kill_leftover_qemu(run_id: str) -> list[int]:
    """SIGKILL every qemu process whose command line references ``run_id``.

    Only used when the tracked pid was lost (error paths): the run id is
    unique per VM and appears in qemu's argv, so a match is ours.
    Returns the pids it killed.
    """
    killed: list[int] = []
    for line in _leftover_qemu(run_id):
        head = line.split(maxsplit=1)[0] if line.split() else ""
        if head.isdigit():
            try:
                os.kill(int(head), signal.SIGKILL)
                killed.append(int(head))
            except ProcessLookupError:
                pass
    if killed:
        deadline = time.monotonic() + 10
        while _leftover_qemu(run_id) and time.monotonic() < deadline:
            time.sleep(0.5)
    return killed


class _PortClaim:
    """Host ports held (bind+listen) for one VM until qemu takes them over."""

    def __init__(self, socks: list[socket.socket]) -> None:
        self._socks = socks

    def release(self) -> None:
        for sock in self._socks:
            try:
                sock.close()
            except OSError:
                pass
        self._socks.clear()


def mgmt_meter_rule(limit: str = "1000/minute") -> dict:
    """A tcp/22 gateway rule row that raises the renderer's per-source
    ssh meter — the agent's documented override surface (a row with
    ``limit`` set replaces the built-in 10/minute default).

    A vm-tier session drives the VM through many short SSH connections
    that ALL arrive from the single slirp source IP; with the default
    meter a combined multi-module run exhausts the bucket, guest-side
    SYNs get dropped and every later connection dies in the banner
    exchange. Production consoles tune exactly this row — the tests do
    the same through the real API instead of weakening the agent.
    """
    return {
        "id": 100,
        "name": "e2e-mgmt-ssh-limit",
        "action": "accept",
        "service_protocol": "tcp",
        "service_ports": "22",
        "limit": limit,
        "log_enabled": False,
        "order_index": 0,
    }


class AgentApi:
    """One in-VM agent's loopback HTTP API (X-Instance-Key authed).

    The factory deploys each agent with a fresh random INSTANCE_API_KEY
    bound to 127.0.0.1 inside the VM, so the client curls it through
    SSH — exactly how the gateway reaches a real host agent.
    """

    def __init__(self, vm: "VmHandle", port: int) -> None:
        self.vm = vm
        self.port = port
        self.api_key = f"vwvm_{secrets.token_hex(16)}"

    def call(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        """Authed HTTP call to the agent; JSON-decoded; fail-loud."""
        cmd = ["curl", "-sS", "--max-time", "60", "-X", method]
        cmd += ["-H", f"X-Instance-Key: {self.api_key}"]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json",
                    "--data", json.dumps(body)]
        cmd += [f"http://127.0.0.1:{self.port}{path}"]
        proc = self.vm.ssh(shlex.join(cmd), check=False)
        if proc.returncode != 0:
            raise VmFactoryError(
                f"agent {method} {path} unreachable: {proc.stderr.strip()}"
            )
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise VmFactoryError(
                f"agent {method} {path} returned non-JSON: {proc.stdout!r}"
            ) from exc


class FirewallAgent(AgentApi):
    """The real in-VM firewall agent driven over SSH to its loopback API."""

    def __init__(self, vm: "VmHandle") -> None:
        super().__init__(vm, AGENT_PORT)

    def apply_ruleset(
        self,
        rules: list,
        *,
        nat_rules: Optional[list] = None,
        routing_rules: Optional[list] = None,
        qos: Optional[list] = None,
    ) -> dict:
        """POST /firewall/apply with X-Instance-Key; asserts clean enforcement.

        ``qos`` mirrors the gateway's qos payload list (interface, algorithm,
        download_kbps/upload_kbps, classes) — the agent's apply pipeline
        renders the nft ruleset AND drives ``tc`` in one dispatch.
        """
        payload = {
            "interfaces": [],
            "rules": rules,
            "nat_rules": nat_rules or [],
            "routing_rules": routing_rules or [],
            "qos": qos,
        }
        resp = self.call("POST", "/firewall/apply", payload)
        if not (
            resp.get("applied") is True
            and resp.get("validation_mode") is False
            and resp.get("errors") == []
        ):
            raise VmFactoryError(f"agent apply did not succeed cleanly: {resp}")
        self.vm._last_applied_payload = payload
        return resp

    def nft_table(self) -> str:
        """`nft list table inet viswall` text ('' when the table is absent)."""
        return self.vm.nft_table()

    def status(self) -> dict:
        return self.call("GET", "/firewall/status")


class VpnAgent(AgentApi):
    """The real in-VM vpn agent (WireGuard site-to-site client manager).

    ``apply`` renders+writes ``/etc/wireguard/client.conf`` and restarts
    ``wg-quick@client`` through ``nsenter -t 1 … systemctl`` — inside the
    VM systemd IS PID 1, so the host-container assumption holds as-is.
    """

    def __init__(self, vm: "VmHandle") -> None:
        super().__init__(vm, VPN_AGENT_PORT)

    def apply(
        self,
        *,
        address: str,
        endpoint: str,
        peer_public_key: str,
        allowed_ips: str,
        private_key: Optional[str] = None,
        persistent_keepalive: int = 25,
        name: str = "e2e-vm-tunnel",
    ) -> dict:
        resp = self.call("POST", "/vpn/apply", {
            "protocol": "wireguard",
            "name": name,
            "address": address,
            "private_key": private_key,
            "endpoint": endpoint,
            "peer_public_key": peer_public_key,
            "allowed_ips": allowed_ips,
            "persistent_keepalive": persistent_keepalive,
        })
        if resp.get("applied") is not True:
            raise VmFactoryError(f"vpn apply did not succeed: {resp}")
        return resp

    def start(self) -> dict:
        resp = self.call("POST", "/vpn/start", {"protocol": "wireguard"})
        if resp.get("success") is not True:
            raise VmFactoryError(f"vpn start did not succeed: {resp}")
        return resp

    def stop(self) -> dict:
        resp = self.call("POST", "/vpn/stop", {"protocol": "wireguard"})
        if resp.get("success") is not True:
            raise VmFactoryError(f"vpn stop did not succeed: {resp}")
        return resp

    def status(self) -> dict:
        return self.call("GET", "/vpn/status")


@dataclass
class _Snapshot:
    name: str
    table: str                 # nft table text at snapshot time
    payload: Optional[dict]    # last agent-applied ruleset, if any


class VmHandle:
    """One disposable VM: identity, forwarded ports, ssh, snapshots."""

    def __init__(self, factory: "VmFactory", vm_id: str, run_dir: Path,
                 key_path: Path, guest_probe_port: int,
                 extra_guest_ports: Tuple[int, ...]) -> None:
        self.factory = factory
        self.vm_id = vm_id
        self.run_dir = run_dir
        self.key_path = key_path
        self.guest_probe_port = guest_probe_port
        self.extra_guest_ports = tuple(extra_guest_ports)
        self.port_map: dict[int, int] = {}  # guest port -> host port
        self.ssh_port = 0
        self._qemu_pid: Optional[int] = None
        self._agent: Optional[FirewallAgent] = None
        self._vpn_agent: Optional[VpnAgent] = None
        self._last_applied_payload: Optional[dict] = None
        self._snapshots: dict[str, _Snapshot] = {}
        self._claim: Optional[_PortClaim] = None
        self._destroyed = False

    # -- reachability -------------------------------------------------------

    @property
    def probe_port(self) -> int:
        """Host port forwarding to the cloud-init probe server."""
        return self.port_map[self.guest_probe_port]

    def host_port(self, guest_port: int) -> int:
        """Host port an extra forwarded guest port answers on."""
        try:
            return self.port_map[guest_port]
        except KeyError:
            raise VmFactoryError(
                f"guest port {guest_port} is not forwarded for {self.vm_id} "
                f"(forwarded: {sorted(self.port_map)})"
            ) from None

    def ssh_line(self) -> str:
        return " ".join(self._ssh_base())

    # -- exec ---------------------------------------------------------------

    def _ssh_base(self) -> list[str]:
        # IdentitiesOnly: the host agent may hold many keys; without it sshd
        # hits MaxAuthTries before our per-run key (T14 debugging note).
        return [
            "ssh",
            "-i", str(self.key_path),
            "-p", str(self.ssh_port),
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=5",
            "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", "LogLevel=ERROR",
            f"{VM_USER}@127.0.0.1",
        ]

    def ssh(self, cmd: str, *, timeout: float = 120, check: bool = True,
            input_text: Optional[str] = None) -> subprocess.CompletedProcess:
        return _sh(self._ssh_base() + [cmd], timeout=timeout, check=check,
                   input_text=input_text)

    def sudo(self, cmd: str, *, timeout: float = 120,
             check: bool = True) -> subprocess.CompletedProcess:
        # bash -c so compound commands (a && b) run entirely as root; sudo
        # would otherwise cover only the first simple command (T14 note).
        return self.ssh(f"sudo -n bash -c {shlex.quote(cmd)}",
                        timeout=timeout, check=check)

    # -- readiness ----------------------------------------------------------

    def wait_ready(self, timeout: Optional[float] = None,
                   probe: bool = True) -> None:
        """Bounded poll for SSH (and the cloud-init probe port when asked)."""
        deadline = time.monotonic() + (timeout or self.factory.boot_timeout)

        def ssh_attempt() -> Tuple[bool, str]:
            attempt = self.ssh("true", timeout=15, check=False)
            return attempt.returncode == 0, f"ssh rc={attempt.returncode}"

        _wait_for(f"{self.vm_id} SSH on port {self.ssh_port}", deadline,
                  ssh_attempt)
        if probe:
            def probe_attempt() -> Tuple[bool, str]:
                proc = _sh(
                    ["curl", "-sS", "--max-time", "5", "-o", "/dev/null",
                     "-w", "%{http_code}",
                     f"http://127.0.0.1:{self.probe_port}/"],
                    check=False,
                )
                return "200" in (proc.stdout or ""), (
                    f"curl rc={proc.returncode} {proc.stdout or ''} "
                    f"{(proc.stderr or '').strip()}"
                )

            _wait_for(f"{self.vm_id} probe (cloud-init done)", deadline,
                      probe_attempt)

    # -- netfilter ----------------------------------------------------------

    def nft_table(self) -> str:
        """`sudo nft list table inet viswall` text; '' when the table is absent."""
        proc = self.sudo("nft list table inet viswall", check=False)
        if proc.returncode == 0:
            return proc.stdout
        if "No such file" in (proc.stderr or ""):
            return ""
        raise VmFactoryError(
            f"nft list table inet viswall failed in {self.vm_id}: "
            f"{proc.stderr.strip()}"
        )

    # -- agent deployment ---------------------------------------------------

    def _push_agent_package(self, service: str, package: str) -> None:
        """Tar the real agent source over SSH and unpack under /opt/viswall."""
        src = REPO_ROOT / "services" / service
        if not (src / package).is_dir():
            raise VmFactoryError(f"agent source missing: {src / package}")
        pipe = (
            f"tar czf - -C {shlex.quote(str(src))} {package} "
            f"| {shlex.join(self._ssh_base())} 'cat > /tmp/vw-agent.tgz'"
        )
        _sh(["bash", "-c", pipe], timeout=120)
        self.sudo(
            f"mkdir -p /opt/viswall && tar xzf /tmp/vw-agent.tgz -C /opt/viswall"
        )

    def _ensure_venv(self) -> None:
        # venv, not --break-system-packages: the cloud image ships a debian
        # typing_extensions without a RECORD file pip cannot uninstall.
        self.sudo(
            "test -x /opt/viswall/venv/bin/pip || "
            f"(python3 -m venv /opt/viswall/venv "
            f"&& /opt/viswall/venv/bin/pip install {AGENT_DEPS})",
            timeout=300,
        )

    def _install_unit(self, unit_name: str, unit_text: str) -> None:
        self.ssh(
            f"sudo -n tee /etc/systemd/system/{unit_name} >/dev/null",
            input_text=unit_text,
        )
        self.sudo(
            f"systemctl daemon-reload && systemctl enable --now {unit_name}"
        )

    def deploy_firewall_agent(self) -> FirewallAgent:
        """Deploy the real services/firewall-service into the VM (idempotent)."""
        if self._agent is not None:
            return self._agent
        self._push_agent_package("firewall-service", "viswall_firewall_agent")
        self._ensure_venv()
        agent = FirewallAgent(self)
        unit = f"""[Unit]
Description=Viswall firewall agent (vm factory)
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/viswall
Environment=INSTANCE_API_KEY={agent.api_key}
Environment=VALIDATION_MODE=0
Environment=AGENT_HOST=127.0.0.1
Environment=FIREWALL_AGENT_PORT={AGENT_PORT}
Environment=STATE_DIR=/var/lib/viswall-firewall
ExecStart=/opt/viswall/venv/bin/python3 -u -m viswall_firewall_agent
Restart=on-failure

[Install]
WantedBy=multi-user.target
"""
        self._install_unit("viswall-firewall.service", unit)
        self._wait_agent(AGENT_PORT)
        self._agent = agent
        return agent

    def deploy_vpn_agent(self) -> VpnAgent:
        """Deploy the real services/vpn-service into the VM (idempotent).

        Same shape as the firewall deploy (tar + shared venv + systemd
        unit, VALIDATION_MODE does not exist on the vpn agent) plus the
        vpn agent's own OS deps: wireguard-tools (``wg``/``wg-quick`` and
        the ``wg-quick@.service`` template unit the agent restarts) and a
        writable /etc/wireguard for ``client.conf``.
        """
        if self._vpn_agent is not None:
            return self._vpn_agent
        self.sudo(
            "apt-get update -qq && apt-get install -y wireguard-tools iproute2",
            timeout=420,
        )
        self.sudo("mkdir -p /etc/wireguard /var/lib/viswall-vpn")
        self._push_agent_package("vpn-service", "viswall_vpn_agent")
        self._ensure_venv()
        agent = VpnAgent(self)
        unit = f"""[Unit]
Description=Viswall vpn agent (vm factory)
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/viswall
Environment=INSTANCE_API_KEY={agent.api_key}
Environment=AGENT_HOST=127.0.0.1
Environment=VPN_AGENT_PORT={VPN_AGENT_PORT}
Environment=STATE_DIR=/var/lib/viswall-vpn
Environment=WG_CONF_DIR=/etc/wireguard
# no gateway inside the VM: the agent's heartbeat loop retries silently
ExecStart=/opt/viswall/venv/bin/python3 -u -m viswall_vpn_agent
Restart=on-failure

[Install]
WantedBy=multi-user.target
"""
        self._install_unit("viswall-vpn.service", unit)
        self._wait_agent(VPN_AGENT_PORT)
        self._vpn_agent = agent
        return agent

    def _wait_agent(self, port: int) -> None:
        def health_attempt() -> Tuple[bool, str]:
            attempt = self.ssh(
                f"curl -sS --max-time 5 http://127.0.0.1:{port}/health",
                check=False,
            )
            return "healthy" in attempt.stdout, (
                attempt.stdout.strip() or attempt.stderr.strip()
            )

        _wait_for(f"{self.vm_id} agent(:{port}) /health",
                  time.monotonic() + 60, health_attempt)

    # -- snapshot / rollback --------------------------------------------------

    def snapshot(self, name: str) -> str:
        """Disk-snapshot the VM and record its netfilter state.

        Clean poweroff → qemu-img snapshot -c → restart on the same
        overlay+seed → SSH+agent ready. Returns the table text captured
        BEFORE the poweroff (what rollback asserts byte-identity against).
        """
        table = self.nft_table()
        payload = self._last_applied_payload
        self._poweroff_qemu()
        overlay = self.run_dir / "disk.qcow2"
        # -c fails on an existing name; a same-name re-snapshot replaces it.
        _sh(["qemu-img", "snapshot", "-d", name, str(overlay)], check=False)
        _sh(["qemu-img", "snapshot", "-c", name, str(overlay)])
        self._start_qemu()
        self.wait_ready(probe=False)
        if self._agent is not None:
            self._wait_agent()
        self._snapshots[name] = _Snapshot(name=name, table=table, payload=payload)
        return table

    def rollback(self, name: str) -> str:
        """Revert disk to the snapshot and restore byte-identical netfilter.

        qemu-img -a restores the overlay; the reboot discards the kernel
        nft table (the agent does not re-apply on boot), so the recorded
        ruleset is re-applied through the real agent API — the renderer
        is deterministic, and byte-identity of the resulting table
        against the snapshot-time text is ASSERTED on every rollback.
        """
        try:
            snap = self._snapshots[name]
        except KeyError:
            raise VmFactoryError(
                f"no snapshot {name!r} on {self.vm_id} "
                f"(have: {sorted(self._snapshots)})"
            ) from None
        self._poweroff_qemu()
        overlay = self.run_dir / "disk.qcow2"
        _sh(["qemu-img", "snapshot", "-a", name, str(overlay)])
        self._start_qemu()
        self.wait_ready(probe=False)
        if self._agent is not None:
            self._wait_agent()
            if snap.payload is not None:
                # runtime netfilter state is not on disk: replay the exact
                # ruleset that was live at snapshot time
                self._agent.apply_ruleset(
                    snap.payload["rules"],
                    nat_rules=snap.payload.get("nat_rules"),
                    routing_rules=snap.payload.get("routing_rules"),
                    qos=snap.payload.get("qos"),
                )
        restored = self.nft_table()
        if restored != snap.table:
            raise VmFactoryError(
                f"{self.vm_id}: netfilter state after rollback(name={name!r}) "
                f"is NOT byte-identical to the snapshot-time table "
                f"({len(snap.table)} vs {len(restored)} bytes)"
            )
        return restored

    # -- qemu lifecycle -------------------------------------------------------

    def _poweroff_qemu(self) -> None:
        """Clean guest shutdown; qemu exits when the guest powers off."""
        self.ssh("sudo -n systemctl poweroff --no-wall", check=False)
        deadline = time.monotonic() + 90
        while self._qemu_pid_alive() and time.monotonic() < deadline:
            time.sleep(1.0)
        if self._qemu_pid_alive():
            self.factory.log(
                f"{self.vm_id}: clean poweroff timed out — SIGTERM to qemu"
            )
            self._stop_qemu_pid()

    def _qemu_pid_alive(self) -> bool:
        pid = self._qemu_pid
        return pid is not None and pid > 0 and Path(f"/proc/{pid}").exists()

    def _stop_qemu_pid(self) -> None:
        """TERM → bounded wait → KILL → bounded wait (T14 teardown shape)."""
        pid = self._qemu_pid
        if not self._qemu_pid_alive():
            return
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 20
        while self._qemu_pid_alive() and time.monotonic() < deadline:
            time.sleep(0.5)
        if self._qemu_pid_alive():
            os.kill(pid, signal.SIGKILL)
            deadline = time.monotonic() + 10
            while self._qemu_pid_alive() and time.monotonic() < deadline:
                time.sleep(0.5)
        if self._qemu_pid_alive():
            raise VmFactoryError(f"qemu pid {pid} survived SIGKILL")

    def _qemu_argv(self) -> list[str]:
        # each forwarded port is its own hostfwd= key inside the netdev
        # option string (comma-joining the VALUES is invalid qemu syntax)
        netdev = f"user,id=net0,hostfwd=tcp:127.0.0.1:{self.ssh_port}-:22"
        for guest in (self.guest_probe_port, *self.extra_guest_ports):
            netdev += f",hostfwd=tcp:127.0.0.1:{self.port_map[guest]}-:{guest}"
        return [
            "qemu-system-x86_64",
            "-enable-kvm", "-cpu", "host",
            "-smp", str(self.factory.smp),
            "-m", str(self.factory.memory_mib),
            "-name", f"process={self.vm_id}",
            "-drive",
            f"file={self.run_dir / 'disk.qcow2'},if=virtio,format=qcow2",
            "-drive",
            f"file={self.run_dir / 'seed.iso'},if=virtio,media=cdrom,"
            "readonly=on,format=raw",
            "-netdev", netdev,
            "-device", "virtio-net-pci,netdev=net0",
            "-display", "none", "-vga", "none",
            "-serial", f"file:{self.run_dir / 'serial.log'}",
            "-daemonize", "-pidfile", str(self.run_dir / "qemu.pid"),
        ]

    def _start_qemu(self) -> None:
        """Start qemu with the TOCTOU-safe port claim (module docstring)."""
        factory = self.factory
        for attempt in range(1, QEMU_START_ATTEMPTS + 1):
            if attempt > 1:
                # bind race or foreign port: re-pick fresh host ports
                # (guest ports are fixed by the seed's cloud-init config)
                self._claim_ports_fresh()
            claim, self._claim = self._claim, None
            if claim is not None:
                claim.release()  # qemu must be able to bind them now
            factory.log(
                f"{self.vm_id}: starting qemu (attempt {attempt}, "
                f"ssh={self.ssh_port}, forwarded={self.port_map})"
            )
            pidfile = self.run_dir / "qemu.pid"
            # qemu writes the pidfile exactly once, at daemonize time —
            # deleting a stale one after the start would erase the new one
            pidfile.unlink(missing_ok=True)
            proc = _sh(self._qemu_argv(), check=False, timeout=60)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()
                if re.search(r"forwarding|Address already in use", detail):
                    factory.log(
                        f"{self.vm_id}: host port bind race "
                        f"({detail.splitlines()[-1] if detail else 'unknown'}); "
                        "retrying with fresh ports"
                    )
                    continue
                raise VmFactoryError(f"qemu failed to start: {detail}")

            pid: Optional[int] = None
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                text = pidfile.read_text().strip() if pidfile.exists() else ""
                if text.isdigit() and Path(f"/proc/{text}").exists():
                    pid = int(text)
                    break
                time.sleep(0.5)
            if pid is None:
                # qemu started but never wrote a live pidfile: it may still
                # be alive — kill by run id so nothing is orphaned
                _kill_leftover_qemu(self.vm_id)
                raise VmFactoryError(
                    f"{self.vm_id}: qemu did not daemonize with a pidfile "
                    "within 15s"
                )
            self._qemu_pid = pid
            claimed = [self.ssh_port, *self.port_map.values()]
            foreign = [p for p in claimed
                       if not _port_owned_by(p, self._qemu_pid)]
            if foreign:
                factory.log(
                    f"{self.vm_id}: ports {foreign} not owned by our qemu "
                    f"(pid {self._qemu_pid}) — killing, retrying fresh ports"
                )
                self._stop_qemu_pid()
                continue
            factory.log(
                f"{self.vm_id}: qemu running (pid {self._qemu_pid}), "
                f"ports verified owned: {claimed}"
            )
            return
        raise VmFactoryError(
            f"{self.vm_id}: could not claim host ports after "
            f"{QEMU_START_ATTEMPTS} attempts"
        )

    def _claim_ports_fresh(self) -> None:
        """Pick and hold fresh host ports for ssh + probe + extras.

        The exact candidate is bound as a LISTENING socket and held until
        qemu starts (claim layer 1): a port another in-process claim
        already holds fails the exact bind and is re-picked.
        """
        factory = self.factory
        guest_ports = (self.guest_probe_port, *self.extra_guest_ports)
        with factory._lock:
            socks: list[socket.socket] = []

            def hold(port: int) -> Optional[socket.socket]:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    sock.bind(("127.0.0.1", port))
                    sock.listen(1)
                except OSError:
                    sock.close()
                    return None
                return sock

            def claim_one(taken: set[int]) -> int:
                for _ in range(_CLAIM_BIND_ATTEMPTS):
                    cand = factory._pick_port()
                    if cand in taken:
                        continue
                    sock = hold(cand)
                    if sock is not None:
                        socks.append(sock)
                        return cand
                raise VmFactoryError(
                    f"{self.vm_id}: could not claim a free host port "
                    f"after {_CLAIM_BIND_ATTEMPTS} binds"
                )

            ssh_port = claim_one(set())
            taken = {ssh_port}
            host_map = {}
            for guest in guest_ports:
                port = claim_one(taken)
                taken.add(port)
                host_map[guest] = port
            factory._claimed.update(taken)
            self.ssh_port = ssh_port
            self.port_map = host_map
            self._claim = _PortClaim(socks)

    def _release_claim(self) -> None:
        if self._claim is not None:
            self._claim.release()
            self._claim = None

    # -- teardown ---------------------------------------------------------------

    def destroy(self, keep_dir: bool = False) -> None:
        """Kill the VM and remove the run dir. Idempotent; always kills qemu."""
        if self._destroyed:
            return
        self._destroyed = True
        self._release_claim()
        self._stop_qemu_pid()
        # a lost-track error path (pidfile never written) can leave qemu
        # alive without a known pid: sweep by run id, then prove zero
        _kill_leftover_qemu(self.vm_id)
        leftovers = _leftover_qemu(self.vm_id)
        if leftovers:
            raise VmFactoryError(f"qemu leftovers after teardown: {leftovers}")
        if not keep_dir:
            shutil.rmtree(self.run_dir, ignore_errors=False)
            if self.run_dir.exists():
                raise VmFactoryError(
                    f"run dir survived teardown: {self.run_dir}"
                )
        self.factory.log(
            f"{self.vm_id}: destroyed (qemu stopped, run dir "
            f"{'kept for diagnostics' if keep_dir else 'removed'})"
        )

    def __enter__(self) -> "VmHandle":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        keep = self.factory.keep_on_failure and exc_type is not None
        self.destroy(keep_dir=keep)


# ---------------------------------------------------------------------------
# cloud-init seed
# ---------------------------------------------------------------------------


def _render_user_data(public_key: str, probe_port: int, hostname: str) -> str:
    """NoCloud user-data: one sudo user with our per-run key, the agent's
    apt deps, and a systemd probe server (the cloud-init-done gate and the
    observable in-VM target for outside probes)."""
    return f"""#cloud-config
hostname: {hostname}
users:
  - name: {VM_USER}
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    lock_passwd: true
    ssh_authorized_keys:
      - {public_key}
ssh_pwauth: false
package_update: true
packages:
  - nftables
  - iptables
  - curl
  - python3-pip
  - python3-venv
write_files:
  - path: /opt/e2e-probe/index.html
    content: |
      viswall-e2e-probe-ok
  - path: /etc/systemd/system/e2e-probe.service
    content: |
      [Unit]
      Description=Viswall E2E probe server (vm factory)
      After=network.target

      [Service]
      Type=simple
      ExecStart=/usr/bin/python3 -m http.server {probe_port} --directory /opt/e2e-probe
      Restart=always

      [Install]
      WantedBy=multi-user.target
runcmd:
  - systemctl daemon-reload
  - systemctl enable --now e2e-probe.service
"""


def _render_meta_data(run_id: str, hostname: str) -> str:
    return f"instance-id: {run_id}\nlocal-hostname: {hostname}\n"


class VmFactory:
    """Creates disposable QEMU/KVM VMs from the cached cloud image.

    Thread-safe: two ``create()`` calls may run concurrently (the
    self-test proves it) — host-port claiming is serialized under a lock
    and every claim is held until qemu owns the port.
    """

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        work_root: Optional[Path] = None,
        *,
        memory_mib: int = 2048,
        smp: int = 2,
        disk_gb: int = 8,
        name_prefix: str = "vm-e2e",
        keep_on_failure: bool = False,
        boot_timeout: float = 300.0,
        download_timeout: float = 600.0,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else (
            Path.home() / ".cache" / "viswall-e2e" / "vm"
        )
        self.work_root = Path(work_root) if work_root else _default_work_root()
        self.memory_mib = memory_mib
        self.smp = smp
        self.disk_gb = disk_gb
        self.name_prefix = name_prefix
        self.keep_on_failure = keep_on_failure
        self.boot_timeout = boot_timeout
        self.download_timeout = download_timeout
        self._lock = threading.Lock()
        self._claimed: set[int] = set()

    @staticmethod
    def log(msg: str) -> None:
        print(f"[vm-factory] {msg}", flush=True)

    # -- image / preflight ---------------------------------------------------

    def preflight(self) -> None:
        for tool in REQUIRED_TOOLS:
            if shutil.which(tool) is None:
                raise VmFactoryError(f"required host tool missing: {tool}")
        kvm = Path("/dev/kvm")
        if not kvm.exists() or not os.access(kvm, os.R_OK | os.W_OK):
            raise VmFactoryError(
                "/dev/kvm missing or not accessible — KVM acceleration is required"
            )

    def ensure_base_image(self) -> bool:
        """Download the noble cloud image once; True if downloaded this run."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        base = self.cache_dir / BASE_IMAGE_NAME
        if base.exists():
            info = _sh(["qemu-img", "info", str(base)]).stdout
            if "file format: qcow2" not in info:
                raise VmFactoryError(f"cached base image is not qcow2: {base}")
            return False
        tmp = self.cache_dir / f"{BASE_IMAGE_NAME}.part"
        self.log(f"downloading {BASE_IMAGE_URL} (once, into {self.cache_dir})")
        _sh(
            ["curl", "-fL", "--retry", "3",
             "--max-time", str(int(self.download_timeout)),
             "-o", str(tmp), BASE_IMAGE_URL],
            timeout=self.download_timeout + 60,
        )
        if tmp.stat().st_size < 500 * 1024 * 1024:
            raise VmFactoryError(
                f"downloaded image implausibly small: {tmp.stat().st_size} bytes"
            )
        info = _sh(["qemu-img", "info", str(tmp)]).stdout
        if "file format: qcow2" not in info:
            raise VmFactoryError("downloaded cloud image is not qcow2 — refusing")
        tmp.replace(base)
        return True

    # -- port picking (callers hold the lock) ----------------------------------

    def _pick_port(self) -> int:
        """A free host port not already claimed by this factory."""
        for _ in range(100):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", 0))
                port = int(sock.getsockname()[1])
            if port not in self._claimed:
                return port
        raise VmFactoryError("no free host port found after 100 picks")

    # -- create ---------------------------------------------------------------

    def create(self, extra_ports: Sequence[int] = ()) -> VmHandle:
        """Boot one fresh VM and wait until it is reachable.

        ``extra_ports``: guest ports to forward (host ports claimed and
        exposed via ``vm.host_port(guest)``) so tests can probe the VM
        from outside.
        """
        self.preflight()
        self.ensure_base_image()
        for guest in extra_ports:
            if guest in ALWAYS_OPEN_GUEST_PORTS or guest == 22:
                raise VmFactoryError(
                    f"extra guest port {guest} collides with an always-open "
                    "port; pick one a test rule can actually block"
                )
        vm_id = (
            f"{self.name_prefix}-{datetime.now():%Y%m%dT%H%M%S}"
            f"-{secrets.token_hex(3)}"
        )
        run_dir = self.work_root / vm_id
        run_dir.mkdir(parents=True, exist_ok=True)
        base_image = self.cache_dir / BASE_IMAGE_NAME
        self.log(f"{vm_id}: run dir {run_dir}")

        handle = VmHandle(
            factory=self, vm_id=vm_id, run_dir=run_dir,
            key_path=run_dir / "id_ed25519",
            guest_probe_port=0, extra_guest_ports=tuple(extra_ports),
        )
        try:
            # guest probe port: outside the always-open set, not an extra
            with self._lock:
                taken = set(int(p) for p in extra_ports)
                while True:
                    cand = self._pick_port()
                    if cand not in taken and cand not in ALWAYS_OPEN_GUEST_PORTS:
                        handle.guest_probe_port = cand
                        break

            overlay = run_dir / "disk.qcow2"
            _sh(["qemu-img", "create", "-f", "qcow2", "-b", str(base_image),
                 "-F", "qcow2", str(overlay)])
            _sh(["qemu-img", "resize", str(overlay), f"{self.disk_gb}G"])
            _sh(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", vm_id,
                 "-f", str(handle.key_path)])
            # work roots may carry default ACLs widening ssh-keygen's 0600
            # to 0640 — ssh then refuses the key ("Permissions too open").
            handle.key_path.chmod(0o600)
            public_key = handle.key_path.with_suffix(".pub").read_text().strip()
            hostname = f"vw{vm_id[-9:].replace('-', '')}"
            (run_dir / "user-data").write_text(
                _render_user_data(public_key, handle.guest_probe_port, hostname)
            )
            (run_dir / "meta-data").write_text(_render_meta_data(vm_id, hostname))
            _sh(["cloud-localds", str(run_dir / "seed.iso"),
                 str(run_dir / "user-data"), str(run_dir / "meta-data")])

            handle._claim_ports_fresh()
            handle._start_qemu()
            handle.wait_ready(probe=True)
            self.log(
                f"{vm_id}: ready (ssh={handle.ssh_port}, "
                f"probe=127.0.0.1:{handle.probe_port})"
            )
            return handle
        except BaseException:
            handle.destroy(keep_dir=self.keep_on_failure)
            raise


def _default_work_root() -> Path:
    """$E2E_RUN_DIR/vm (runner context), else gitignored runs/, else tmp."""
    run_dir = os.environ.get("E2E_RUN_DIR", "").strip()
    if run_dir:
        return Path(run_dir) / "vm"
    runs = REPO_ROOT / "tests" / "e2e" / "runs"
    if runs.is_dir():
        return runs
    return Path(tempfile.mkdtemp(prefix="vm-e2e-"))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _cli() -> int:
    parser = argparse.ArgumentParser(
        description="T15: disposable per-run QEMU/KVM VM factory for the "
                    "viswall E2E vm tier."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preflight", help="check host tools, KVM and the image cache")
    boot = sub.add_parser("boot", help="boot one VM, print reachability, destroy")
    boot.add_argument("--keep", action="store_true",
                      help="keep the VM + run dir (manual cleanup)")
    boot.add_argument("--memory", type=int, default=2048)
    boot.add_argument("--smp", type=int, default=2)
    boot.add_argument("--disk-gb", type=int, default=8)
    boot.add_argument("--extra-port", type=int, action="append", default=[],
                      help="guest port to forward (repeatable)")
    args = parser.parse_args()

    if args.cmd == "preflight":
        factory = VmFactory()
        factory.preflight()
        downloaded = factory.ensure_base_image()
        factory.log(
            f"preflight OK; base image "
            f"{'downloaded' if downloaded else 'cached'}: "
            f"{factory.cache_dir / BASE_IMAGE_NAME}"
        )
        return 0

    factory = VmFactory(memory_mib=args.memory, smp=args.smp,
                        disk_gb=args.disk_gb, keep_on_failure=True)
    t0 = time.monotonic()
    vm = factory.create(extra_ports=args.extra_port)
    try:
        kernel = vm.ssh("uname -r").stdout.strip()
        pid1 = vm.ssh("ps -p 1 -o comm=").stdout.strip()
        factory.log(f"boot OK in {time.monotonic() - t0:.1f}s: "
                    f"kernel={kernel} pid1={pid1!r}")
        print(f"ssh:   {vm.ssh_line()}")
        print(f"probe: curl http://127.0.0.1:{vm.probe_port}/")
        for guest in vm.extra_guest_ports:
            print(f"extra guest {guest}: host {vm.host_port(guest)}")
        if args.keep:
            print(f"(kept running; run dir {vm.run_dir} — clean up manually)")
    finally:
        if not args.keep:
            vm.destroy()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(_cli())
    except VmFactoryError as exc:
        print(f"[vm-factory FATAL] {exc}", file=sys.stderr)
        sys.exit(1)
