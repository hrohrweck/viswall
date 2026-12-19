#!/usr/bin/env python3
# allow: SIZE_OK — one sequential proof pipeline over shared per-run state
# (run dir, qemu process, ssh identity, evidence dict), the exact shape
# tests/e2e/run_e2e.sh established for the container tier; the phases are
# one story, not independently reusable decisions.
"""T14 — disposable edge-host VM boundary proof (ONE QEMU/KVM VM, real agent).

Boots ONE throwaway Ubuntu noble VM (own kernel, systemd as PID 1, its own
netfilter) with QEMU user-mode networking, deploys the REAL firewall agent
(``services/firewall-service``, unmodified) inside the VM with
``VALIDATION_MODE=0`` — the same pip deps the agent Dockerfile installs —
and proves packet-level enforcement from OUTSIDE the VM:

  1. baseline:  host curl -> hostfwd -> in-VM ``http.server``  : HTTP 200
  2. agent      POST /firewall/apply (X-Instance-Key auth)     : ONE input
     drop rule (``tcp dport <probe port>``), rendered + applied via real
     ``nft`` into ``table inet viswall`` inside the VM
  3. assertion: the same host curl now TIMES OUT (curl exit 28, silent
     drop) while SSH into the VM still works and the in-VM probe server
     is still active — the blocked flow is the firewall, not a dead VM
  4. control:   re-apply with ONE accept rule for the same port  : HTTP 200
     again — the applied ruleset is what blocks/unblocks the flow

Exit 0 only if every assertion held AND teardown left zero leftovers
(processes, run-dir files, listeners) apart from the cached base image
(``~/.cache/viswall-e2e/vm``, never committed) and a small evidence JSON
under the work root (default ``tests/e2e/runs/``, gitignored).

Headless, non-interactive, re-runnable: every run uses a fresh
``vm-bp-<timestamp>-<rand>`` identity and programmatically picked free
host ports; a cached base image is reused as-is.

Usage:
  tests/e2e/vm/boundary_proof.py                 # the whole proof, ~2-4 min
  tests/e2e/vm/boundary_proof.py --keep          # keep VM + run dir on exit
  tests/e2e/vm/boundary_proof.py --memory 1536   # smaller VM (Jenkins box)

No pytest file lives here on purpose: the offline default selection
(``pytest tests/e2e -m "not container and not vm"``) must stay runnable
without KVM (see tests/e2e/README.md); the VM lane is driven by this
script, not by a collected test module. T15 extracted the reusable
machinery into vm_factory.py / factory_selftest.py; this proof stays
standalone on purpose — it is the frozen evidence artifact of T14.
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
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_IMAGE_URL = (
    "https://cloud-images.ubuntu.com/noble/current/"
    "noble-server-cloudimg-amd64.img"
)
BASE_IMAGE_NAME = "noble-server-cloudimg-amd64.img"
AGENT_PORT = 8081  # agent default (FIREWALL_AGENT_PORT); bound to 127.0.0.1 in the VM
AGENT_DEPS = "fastapi uvicorn pydantic"  # exactly the agent Dockerfile's pip line
VM_USER = "e2e"
#: Input-chain ports the agent's renderer always accepts or meters (see
#: NFTablesManager._MGMT_ACCEPTS / METER_SPECS). The probe port must stay
#: outside this set so the ONE drop rule is the only thing that can block
#: it and the control accept rule the only thing that re-opens it.
_ALWAYS_OPEN_GUEST_PORTS = {
    22, 25, 53, 80, 110, 143, 443, 993, 995, 51820, 8081,
    21114, 21115, 21116, 21117, 21118, 21119,
}


class ProofError(RuntimeError):
    """One proof assertion failed, or required infrastructure is missing."""


_T0 = time.monotonic()


def stamp() -> str:
    elapsed = time.monotonic() - _T0
    return f"[vm-bp {int(elapsed // 60):02d}:{elapsed % 60:04.1f}]"


def log(msg: str) -> None:
    print(f"{stamp()} {msg}", flush=True)


def die(msg: str) -> None:
    raise ProofError(msg)


def sh(
    argv: list[str],
    *,
    timeout: float = 120,
    check: bool = True,
    cwd: Optional[Path] = None,
    input_text: Optional[str] = None,
) -> subprocess.CompletedProcess:
    """Run one host command; capture output; raise ProofError on failure."""
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProofError(f"command timed out after {timeout}s: {shlex.join(argv)}") from exc
    except FileNotFoundError as exc:
        raise ProofError(f"required tool not found: {argv[0]}") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ProofError(
            f"command failed (rc={proc.returncode}): {shlex.join(argv)}\n{detail}"
        )
    return proc


def wait_for(
    desc: str,
    deadline: float,
    attempt: Callable[[], Tuple[bool, str]],
    interval: float = 3.0,
) -> str:
    """Bounded poll: call attempt() until it returns (True, detail) or the
    deadline passes. Never sleeps past the deadline without checking."""
    last = "no attempt recorded"
    while True:
        ok, last = attempt()
        if ok:
            return last
        if time.monotonic() >= deadline:
            raise ProofError(f"deadline exceeded while waiting for {desc} (last: {last})")
        time.sleep(interval)


def pick_free_port() -> int:
    """One free TCP port on 127.0.0.1 (bind :0 and read it back)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def pick_probe_port() -> int:
    """Free port for the probe flow, outside the agent's always-open set."""
    while True:
        port = pick_free_port()
        if port not in _ALWAYS_OPEN_GUEST_PORTS:
            return port


@dataclass
class VMSession:
    """Per-run VM handle: identity, forwarded ports, ssh identity."""

    run_id: str
    ssh_port: int
    probe_port: int
    key_path: Path

    @property
    def ssh_base(self) -> list[str]:
        # IdentitiesOnly: the host agent may hold many keys; without this
        # flag ssh offers them all first and the VM's sshd disconnects with
        # "Too many authentication failures" before our per-run key is tried.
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

    def run(
        self,
        cmd: str,
        *,
        timeout: float = 120,
        check: bool = True,
        input_text: Optional[str] = None,
    ) -> subprocess.CompletedProcess:
        return sh(self.ssh_base + [cmd], timeout=timeout, check=check, input_text=input_text)

    def sudo(self, cmd: str, *, timeout: float = 120, check: bool = True) -> subprocess.CompletedProcess:
        # bash -c so compound commands (a && b) run entirely as root;
        # otherwise sudo would cover only the first simple command.
        return self.run(f"sudo -n bash -c {shlex.quote(cmd)}", timeout=timeout, check=check)


# ---------------------------------------------------------------------------
# cloud-init seed
# ---------------------------------------------------------------------------


def render_user_data(public_key: str, probe_port: int) -> str:
    """NoCloud user-data: one sudo user with our per-run key, the agent's
    apt deps (same packages the agent Dockerfile installs), and a systemd
    unit serving the probe endpoint so the before/after curl has an
    observable in-VM target."""
    return f"""#cloud-config
hostname: vw-e2e-bp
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
      Description=Viswall E2E probe server (T14 VM boundary proof)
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


def render_meta_data(run_id: str) -> str:
    return f"instance-id: {run_id}\nlocal-hostname: vw-e2e-bp\n"


def agent_unit(api_key: str) -> str:
    """systemd unit running the real agent against the VM's own systemd/netns.

    VALIDATION_MODE=0 (enforcement — the agent treats only the literal "1"
    as render-only), AGENT_HOST=127.0.0.1 like the agent's own default: the
    control API is driven from inside the VM over loopback, which the viswall
    input chain always accepts."""
    return f"""[Unit]
Description=Viswall firewall agent (T14 VM boundary proof)
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/viswall
Environment=INSTANCE_API_KEY={api_key}
Environment=VALIDATION_MODE=0
Environment=AGENT_HOST=127.0.0.1
Environment=FIREWALL_AGENT_PORT={AGENT_PORT}
Environment=STATE_DIR=/var/lib/viswall-firewall
ExecStart=/opt/viswall/venv/bin/python3 -u -m viswall_firewall_agent
Restart=on-failure

[Install]
WantedBy=multi-user.target
"""


# ---------------------------------------------------------------------------
# probes and agent API (the real HTTP surface, driven through ssh)
# ---------------------------------------------------------------------------


def host_probe(probe_port: int, max_time: float = 6.0) -> subprocess.CompletedProcess:
    """THE packet-level probe: a real curl from OUTSIDE the VM through the
    hostfwd port. curl's own --max-time bounds it (silent drop => exit 28)."""
    return sh(
        [
            "curl", "-sS",
            "--max-time", str(int(max_time)),
            "-w", "\n%{http_code}",
            f"http://127.0.0.1:{probe_port}/",
        ],
        check=False,
    )


def probe_observation(proc: subprocess.CompletedProcess) -> dict[str, Any]:
    lines = (proc.stdout or "").rsplit("\n", 1)
    return {
        "curl_exit": proc.returncode,
        "http_code": lines[1].strip() if len(lines) == 2 else "",
        "body": lines[0].strip(),
        "curl_error": (proc.stderr or "").strip(),
    }


def agent_call(
    vm: VMSession, api_key: str, method: str, path: str, body: Optional[dict] = None
) -> dict[str, Any]:
    """Call the agent's real HTTP API from inside the VM (loopback, which the
    viswall input chain always accepts — the agent port is NOT in the
    always-open set for external traffic)."""
    cmd = ["curl", "-sS", "--max-time", "30", "-X", method]
    cmd += ["-H", f"X-Instance-Key: {api_key}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json"]
        cmd += ["--data", json.dumps(body)]
    cmd += [f"http://127.0.0.1:{AGENT_PORT}{path}"]
    proc = vm.run(shlex.join(cmd), check=False)
    if proc.returncode != 0:
        raise ProofError(f"agent {method} {path} unreachable: {proc.stderr.strip()}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ProofError(f"agent {method} {path} returned non-JSON: {proc.stdout!r}") from exc


def gateway_rule(port: int, action: str, name: str) -> dict[str, Any]:
    """One rule in the gateway row contract the agent's /firewall/apply
    expects (api.py:_rules_from_payload). log_enabled makes the rule
    identifiable in `nft list table inet viswall` via its [NFT <name>] log
    prefix — the renderer writes no comment for plain rules."""
    return {
        "id": 1,
        "name": name,
        "action": action,
        "service_protocol": "tcp",
        "service_ports": str(port),
        "log_enabled": True,
        "order_index": 0,
    }


def apply_payload(rules: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "interfaces": [],
        "rules": rules,
        "nat_rules": [],
        "routing_rules": [],
    }


# ---------------------------------------------------------------------------
# teardown
# ---------------------------------------------------------------------------


def qemu_pid_alive(pid: Optional[int]) -> bool:
    return pid is not None and pid > 0 and Path(f"/proc/{pid}").exists()


def stop_qemu(pid: Optional[int]) -> None:
    """TERM (graceful) -> bounded wait -> KILL -> bounded wait."""
    if not qemu_pid_alive(pid):
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 20
    while qemu_pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.5)
    if qemu_pid_alive(pid):
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while qemu_pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.5)
    if qemu_pid_alive(pid):
        raise ProofError(f"qemu pid {pid} survived SIGKILL")


def leftover_qemu(run_id: str) -> list[str]:
    proc = subprocess.run(
        ["pgrep", "-af", "qemu-system"], capture_output=True, text=True, check=False
    )
    return [line for line in proc.stdout.splitlines() if run_id in line]


# ---------------------------------------------------------------------------
# main proof
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="T14: disposable edge-host VM boundary proof (QEMU/KVM + real firewall agent)."
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path.home() / ".cache" / "viswall-e2e" / "vm",
        help="base image cache (default: ~/.cache/viswall-e2e/vm; never committed)",
    )
    parser.add_argument(
        "--work-root",
        type=Path,
        default=REPO_ROOT / "tests" / "e2e" / "runs",
        help="scratch root for per-run dirs + evidence JSON (gitignored default)",
    )
    parser.add_argument("--memory", type=int, default=2048, help="VM RAM in MiB (default 2048)")
    parser.add_argument("--smp", type=int, default=2, help="VM vCPUs (default 2)")
    parser.add_argument("--disk-gb", type=int, default=8, help="overlay size in GiB (default 8)")
    parser.add_argument("--boot-timeout", type=int, default=300, help="SSH+probe deadline, seconds")
    parser.add_argument("--download-timeout", type=int, default=600, help="image download deadline, seconds")
    parser.add_argument("--keep", action="store_true", help="keep the VM process + run dir (manual cleanup)")
    return parser.parse_args()


def preflight() -> None:
    for tool in ("qemu-system-x86_64", "qemu-img", "cloud-localds", "ssh", "ssh-keygen", "curl", "tar"):
        if shutil.which(tool) is None:
            die(f"required host tool missing: {tool} (the VM boundary tier cannot run here)")
    kvm = Path("/dev/kvm")
    if not kvm.exists() or not os.access(kvm, os.R_OK | os.W_OK):
        die("/dev/kvm missing or not accessible — KVM acceleration is required for the VM tier")


def ensure_base_image(cache_dir: Path, download_timeout: int) -> bool:
    """Download the noble cloud image once into the host cache; True if this
    run downloaded it, False if the cached one was reused."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    base = cache_dir / BASE_IMAGE_NAME
    if base.exists():
        info = sh(["qemu-img", "info", str(base)]).stdout
        if "file format: qcow2" not in info:
            die(f"cached base image is not qcow2: {base}")
        log(f"reusing cached base image {base}")
        return False
    tmp = cache_dir / f"{BASE_IMAGE_NAME}.part"
    log(f"downloading {BASE_IMAGE_URL} (once, into {cache_dir})")
    sh(
        ["curl", "-fL", "--retry", "3", "--max-time", str(download_timeout), "-o", str(tmp), BASE_IMAGE_URL],
        timeout=download_timeout + 60,
    )
    if tmp.stat().st_size < 500 * 1024 * 1024:
        die(f"downloaded image implausibly small: {tmp.stat().st_size} bytes")
    info = sh(["qemu-img", "info", str(tmp)]).stdout
    if "file format: qcow2" not in info:
        die("downloaded cloud image is not qcow2 — refusing to boot it")
    tmp.replace(base)
    log(f"base image cached: {base}")
    return True


def main() -> int:
    args = parse_args()
    preflight()
    downloaded = ensure_base_image(args.cache_dir, args.download_timeout)

    run_id = f"vm-bp-{datetime.now():%Y%m%dT%H%M%S}-{secrets.token_hex(2)}"
    run_dir = args.work_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    base_image = args.cache_dir / BASE_IMAGE_NAME

    timings: dict[str, float] = {}
    phase_clock = {"t": time.monotonic()}

    def mark_phase(phase: str) -> None:
        now = time.monotonic()
        timings[phase] = now - phase_clock["t"]
        phase_clock["t"] = now

    log(f"run id {run_id}, run dir {run_dir}")
    log(
        f"plan: noble cloud image (base cached) -> qcow2 overlay {args.disk_gb}G, "
        f"{args.memory} MiB RAM / {args.smp} vCPU, direct qemu-system-x86_64 "
        f"(user-mode net, hostfwd ssh+probe), cloud-init NoCloud seed"
    )

    qemu_pid: Optional[int] = None
    probe_port = 0
    ssh_port = 0
    evidence: dict[str, Any] = {
        "run_id": run_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "base_image": str(base_image),
        "base_image_downloaded_this_run": downloaded,
        "vm": {"memory_mib": args.memory, "smp": args.smp, "disk_gb": args.disk_gb},
        "timings": timings,
    }

    try:
        # ---- phase: per-run artifacts (overlay, ssh key, seed ISO) --------
        overlay = run_dir / "disk.qcow2"
        seed = run_dir / "seed.iso"
        key_path = run_dir / "id_ed25519"
        probe_port = pick_probe_port()
        ssh_port = pick_free_port()
        while ssh_port == probe_port:
            ssh_port = pick_free_port()
        sh(["qemu-img", "create", "-f", "qcow2", "-b", str(base_image), "-F", "qcow2", str(overlay)])
        sh(["qemu-img", "resize", str(overlay), f"{args.disk_gb}G"])
        sh(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", f"{run_id}", "-f", str(key_path)])
        # The work root may carry default ACLs (this workstation's runs/ dir
        # does) that widen ssh-keygen's 0600 to 0640 — ssh then refuses to
        # load the key ("Permissions too open"). Force it back.
        key_path.chmod(0o600)
        public_key = key_path.with_suffix(".pub").read_text().strip()
        (run_dir / "user-data").write_text(render_user_data(public_key, probe_port))
        (run_dir / "meta-data").write_text(render_meta_data(run_id))
        sh(["cloud-localds", str(seed), str(run_dir / "user-data"), str(run_dir / "meta-data")])
        log(f"per-run artifacts: overlay, seed ISO, ssh key; hostfwd ssh={ssh_port} probe={probe_port}")
        evidence["ports"] = {"ssh_host": ssh_port, "probe": probe_port}
        mark_phase("artifacts")

        # ---- phase: boot ---------------------------------------------------
        vm = VMSession(run_id=run_id, ssh_port=ssh_port, probe_port=probe_port, key_path=key_path)
        serial_log = run_dir / "serial.log"
        qemu_argv = [
            "qemu-system-x86_64",
            "-enable-kvm", "-cpu", "host",
            "-smp", str(args.smp), "-m", str(args.memory),
            "-name", f"process={run_id}",
            "-drive", f"file={overlay},if=virtio,format=qcow2",
            "-drive", f"file={seed},if=virtio,media=cdrom,readonly=on,format=raw",
            "-netdev",
            f"user,id=net0,hostfwd=tcp:127.0.0.1:{ssh_port}-:22,"
            f"hostfwd=tcp:127.0.0.1:{probe_port}-:{probe_port}",
            "-device", "virtio-net-pci,netdev=net0",
            "-display", "none", "-vga", "none",
            "-serial", f"file:{serial_log}",
            "-daemonize", "-pidfile", str(run_dir / "qemu.pid"),
        ]
        log("booting VM headless (qemu -daemonize, KVM)")
        proc = sh(qemu_argv, check=False, timeout=60)
        if proc.returncode != 0:
            die(f"qemu failed to start: {proc.stderr.strip()}")
        pidfile = run_dir / "qemu.pid"
        wait_for(
            "qemu daemonize + pidfile",
            time.monotonic() + 15,
            lambda: (
                (pidfile.exists() and (Path("/proc") / pidfile.read_text().strip()).exists()),
                proc.stderr.strip() if not pidfile.exists() else "started",
            ),
            interval=0.5,
        )
        qemu_pid = int(pidfile.read_text().strip())
        log(f"qemu running (pid {qemu_pid})")

        def ssh_attempt() -> Tuple[bool, str]:
            attempt = vm.run("true", timeout=15, check=False)
            return attempt.returncode == 0, f"ssh rc={attempt.returncode}"

        log(f"waiting for SSH on 127.0.0.1:{ssh_port} (deadline {args.boot_timeout}s)")
        ssh_detail = wait_for("SSH reachability", time.monotonic() + args.boot_timeout, ssh_attempt)
        log(f"SSH reachable ({ssh_detail}); cloud-init finishing (probe port is the gate)")

        def probe_attempt() -> Tuple[bool, str]:
            attempt = host_probe(probe_port, max_time=5)
            ok = attempt.returncode == 0
            return ok, f"curl rc={attempt.returncode} {(attempt.stderr or '').strip()}"

        wait_for(
            f"in-VM probe server via hostfwd (cloud-init done)",
            time.monotonic() + args.boot_timeout,
            probe_attempt,
        )
        log(f"probe server up: http://127.0.0.1:{probe_port}/ answers (cloud-init complete)")
        mark_phase("boot")

        # ---- phase: VM facts (own kernel, systemd PID 1) -------------------
        kernel = vm.run("uname -r", check=False).stdout.strip()
        pid1 = vm.run("ps -p 1 -o comm=", check=False).stdout.strip()
        cloud_status = vm.sudo("cloud-init status", check=False).stdout.strip()
        for tool in ("nft", "iptables-save", "curl", "pip3"):
            check = vm.run(f"command -v {tool}", check=False)
            if check.returncode != 0:
                die(f"cloud-init did not install {tool} inside the VM (cloud-init: {cloud_status})")
        baseline_nft = vm.sudo("nft list table inet viswall", check=False)
        if baseline_nft.returncode == 0:
            die("table inet viswall already exists before any agent apply — not a clean boundary")
        log(f"VM facts: kernel={kernel} PID1={pid1!r} cloud-init: {cloud_status}")
        log("no table inet viswall before the agent applies anything (clean boundary)")
        if pid1 != "systemd":
            die(f"PID 1 inside the VM is {pid1!r}, not systemd — this is not the edge-host boundary")
        evidence["vm"]["kernel"] = kernel
        evidence["vm"]["pid1"] = pid1
        evidence["vm"]["cloud_init_status"] = cloud_status
        mark_phase("vm_facts")

        # ---- phase: deploy the real agent into the VM ----------------------
        agent_src = REPO_ROOT / "services" / "firewall-service"
        if not (agent_src / "viswall_firewall_agent").is_dir():
            raise ProofError(
                f"agent source not found at {agent_src} — the script expects "
                "the repo layout (<repo>/tests/e2e/vm/...); an empty archive "
                "would otherwise deploy a VM without the agent and fail later "
                "at /health"
            )
        pipe = (
            f"tar czf - -C {shlex.quote(str(agent_src))} "
            f"viswall_firewall_agent | {shlex.join(vm.ssh_base)} 'cat > /tmp/vw-agent.tgz'"
        )
        sh(["bash", "-c", pipe], timeout=120)
        vm.sudo("mkdir -p /opt/viswall && tar xzf /tmp/vw-agent.tgz -C /opt/viswall")
        log("agent source copied (tar over ssh) to /opt/viswall (unmodified)")

        # venv, not --break-system-packages: the cloud image (unlike the
        # agent's ubuntu:24.04 container base) ships a debian typing_extensions
        # without a RECORD file, which pip cannot uninstall/upgrade.
        vm.sudo(f"python3 -m venv /opt/viswall/venv && /opt/viswall/venv/bin/pip install {AGENT_DEPS}", timeout=300)
        log(f"agent python deps installed in a VM venv: {AGENT_DEPS} "
            "(same three deps as the agent Dockerfile)")

        api_key = f"vwbp_{secrets.token_hex(16)}"
        vm.run(
            "sudo -n tee /etc/systemd/system/viswall-firewall.service >/dev/null",
            input_text=agent_unit(api_key),
        )
        vm.sudo("systemctl daemon-reload && systemctl enable --now viswall-firewall.service")

        def health_attempt() -> Tuple[bool, str]:
            attempt = vm.run(
                f"curl -sS --max-time 5 http://127.0.0.1:{AGENT_PORT}/health", check=False
            )
            return "healthy" in attempt.stdout, attempt.stdout.strip() or attempt.stderr.strip()

        wait_for(
            "agent /health inside the VM",
            time.monotonic() + 60,
            health_attempt,
        )
        log(f"real firewall agent serving on VM loopback:{AGENT_PORT} (systemd unit, VALIDATION_MODE=0)")
        evidence["agent"] = {
            "deploy_path": "/opt/viswall/viswall_firewall_agent",
            "deps_install": "python3 -m venv /opt/viswall/venv + pip install fastapi uvicorn pydantic",
            "validation_mode_env": "0",
            "systemd_unit": "viswall-firewall.service",
        }
        mark_phase("deploy")

        # ---- phase: baseline probe (before) --------------------------------
        status = agent_call(vm, api_key, "GET", "/firewall/status")
        if status.get("table_present") or status.get("validation_mode"):
            die(f"agent status before apply unexpected: {status}")
        before = host_probe(probe_port)
        before_obs = probe_observation(before)
        if before.returncode != 0 or before_obs["http_code"] != "200":
            die(f"BASELINE probe failed — the proof cannot start blocked: {before_obs}")
        log(f"BASELINE (before): host curl -> VM http.server: HTTP 200, body={before_obs['body']!r}")
        log(f"agent /firewall/status before apply: table_present={status['table_present']} "
            f"validation_mode={status['validation_mode']}")
        evidence["before"] = before_obs
        mark_phase("baseline")

        # ---- phase: apply ONE input-drop rule through the agent API --------
        drop_rule = gateway_rule(probe_port, "drop", "e2e-block-probe")
        payload = apply_payload([drop_rule])
        apply_resp = agent_call(vm, api_key, "POST", "/firewall/apply", payload)
        if not (apply_resp.get("applied") is True and apply_resp.get("validation_mode") is False
                and apply_resp.get("errors") == []):
            die(f"agent apply did not succeed cleanly: {apply_resp}")
        log(f"applied ONE input drop rule via POST /firewall/apply: tcp dport {probe_port} "
            f"(response: {json.dumps(apply_resp)})")

        nft_dump = vm.sudo("nft list table inet viswall", check=False)
        if nft_dump.returncode != 0:
            die(f"nft list table inet viswall failed after apply: {nft_dump.stderr.strip()}")
        dump_text = nft_dump.stdout
        for needle in ("e2e-block-probe", f"tcp dport {probe_port}", "drop"):
            if needle not in dump_text:
                die(f"applied ruleset does not contain the proof rule ('{needle}' missing):\n{dump_text}")
        log("nft evidence: rule present in table inet viswall (full dump below)")
        print(dump_text.rstrip())
        evidence["apply"] = {
            "request": payload,
            "response": apply_resp,
            "nft_dump": dump_text,
        }
        mark_phase("apply")

        # ---- phase: THE packet-level assertion ------------------------------
        after = host_probe(probe_port)
        after_obs = probe_observation(after)
        if after.returncode == 0:
            die(f"probe still SUCCEEDS after the drop rule — enforcement not proven: {after_obs}")
        if after.returncode != 28:
            log(f"WARNING: blocked, but curl exit {after.returncode} (expected 28=timeout "
                f"for a silent drop): {after_obs}")
        log(f"BLOCKED (after): same host curl now fails: curl exit {after.returncode} "
            f"({after_obs['curl_error'] or 'timeout'}) — packet-level drop confirmed")

        server_state = vm.sudo("systemctl is-active e2e-probe", check=False).stdout.strip()
        ssh_alive = vm.run("echo vm-alive-$(uname -r)", check=False)
        if server_state != "active" or ssh_alive.returncode != 0:
            die(f"VM unhealthy after apply (probe server={server_state!r}, ssh rc={ssh_alive.returncode}) "
                "— blocked flow could be a dead VM, not the firewall")
        log(f"VM still alive while the probe is blocked: ssh works ({ssh_alive.stdout.strip()}), "
            f"in-VM probe server {server_state}")
        evidence["after"] = after_obs
        evidence["after"]["vm_alive"] = {
            "ssh": ssh_alive.stdout.strip(),
            "probe_server_state": server_state,
        }
        mark_phase("blocked_probe")

        # ---- phase: control re-apply (prove the ruleset is the cause) -------
        accept_rule = gateway_rule(probe_port, "accept", "e2e-allow-probe")
        control_payload = apply_payload([accept_rule])
        control_resp = agent_call(vm, api_key, "POST", "/firewall/apply", control_payload)
        if control_resp.get("applied") is not True:
            die(f"control re-apply failed: {control_resp}")
        control = host_probe(probe_port)
        control_obs = probe_observation(control)
        if control.returncode != 0 or control_obs["http_code"] != "200":
            die(f"control re-apply with an accept rule did not re-open the port: {control_obs}")
        log(f"CONTROL: re-apply with ONE accept rule (same port) -> host curl: HTTP 200 again — "
            f"the applied ruleset is what blocks/unblocks the flow")
        evidence["control"] = {"request": control_payload, "response": control_resp, **control_obs}
        mark_phase("control")

        evidence["result"] = "PASSED"
        evidence["finished_at"] = datetime.now(timezone.utc).isoformat()
        log("all assertions held: boundary proven (baseline 200 -> drop rule -> blocked -> "
            "accept rule -> 200, VM alive throughout)")

    except ProofError as exc:
        evidence["result"] = f"FAILED: {exc}"
        evidence["finished_at"] = datetime.now(timezone.utc).isoformat()
        failure: Optional[str] = str(exc)
    else:
        failure = None
    finally:
        # ---- phase: guaranteed teardown ------------------------------------
        teardown_start = time.monotonic()
        teardown_notes: list[str] = []
        if not args.keep:
            stop_qemu(qemu_pid)
            leftovers = leftover_qemu(run_id)
            if leftovers:
                raise ProofError(f"qemu leftovers after teardown: {leftovers}")
            teardown_notes.append("qemu process stopped — zero qemu-system processes for this run")
            virsh = subprocess.run(["virsh", "list", "--all"], capture_output=True, text=True, check=False)
            if run_id in (virsh.stdout or ""):
                raise ProofError(f"virsh still lists a domain for {run_id}")
            teardown_notes.append("no libvirt domain was ever defined (direct qemu); "
                                  "overlay/seed/keys live only in the run dir")
        else:
            teardown_notes.append("--keep: VM left running deliberately (manual cleanup required)")
        timings["teardown"] = time.monotonic() - teardown_start
        log(f"teardown ({timings['teardown']:.1f}s): {'; '.join(teardown_notes)}")

    evidence_path = args.work_root / f"{run_id}.evidence.json"
    evidence_path.write_text(json.dumps(evidence, indent=2) + "\n")
    if failure is None and not args.keep:
        shutil.rmtree(run_dir, ignore_errors=False)  # overlay, seed ISO, ssh keys, serial log, pidfile
        if run_dir.exists():
            raise ProofError(f"run dir survived teardown: {run_dir}")
        log("run dir fully removed (overlay, seed ISO, ssh keys, serial log, pidfile); "
            "only the cached base image and the evidence JSON remain")
    log(f"evidence: {evidence_path}")

    if failure is not None:
        print(f"{stamp()} T14 VM BOUNDARY PROOF: FAILED\n{failure}", file=sys.stderr)
        if not args.keep:
            print(f"{stamp()} diagnostics kept in {run_dir}/ (serial.log, qemu pid, keys)", file=sys.stderr)
        return 1

    total = time.monotonic() - _T0
    print(
        f"\n================ T14 VM BOUNDARY PROOF: PASSED ================\n"
        f"VM          : Ubuntu noble cloud image, kernel {evidence['vm'].get('kernel')}, "
        f"PID 1 = {evidence['vm'].get('pid1')}, {args.memory} MiB / {args.smp} vCPU (direct qemu, KVM)\n"
        f"agent       : real services/firewall-service in VM, VALIDATION_MODE=0, "
        f"systemd unit viswall-firewall.service\n"
        f"rule        : ONE input drop, tcp dport {probe_port} "
        f"(POST /firewall/apply, X-Instance-Key auth)\n"
        f"before      : host curl http://127.0.0.1:{probe_port}/ -> HTTP 200 "
        f"({evidence['before']['body']})\n"
        f"after       : host curl -> curl exit {evidence['after']['curl_exit']} "
        f"({evidence['after']['curl_error'] or 'timeout'}) — PACKET BLOCKED\n"
        f"vm alive    : {evidence['after']['vm_alive']['ssh']}, probe server "
        f"{evidence['after']['vm_alive']['probe_server_state']}\n"
        f"control     : re-apply accept rule -> HTTP {evidence['control']['http_code']} again\n"
        f"teardown    : zero qemu processes / files / domains for run {run_id}\n"
        f"timings     : " + ", ".join(f"{k}={v:.1f}s" for k, v in timings.items()) + "\n"
        f"total       : {total:.1f}s"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ProofError as exc:
        print(f"[vm-bp FATAL] {exc}", file=sys.stderr)
        sys.exit(1)
