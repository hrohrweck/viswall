# T14 — VM Boundary Proof: one disposable edge-host VM, real agent, packet-level enforcement

Proof run 2026-12-19 on the workstation (`wopr`), by
`tests/e2e/vm/boundary_proof.py` (T14 of the VM-tier plan,
`docs/vm-tier-feasibility.md` is the GO decision this executes). Question
answered: can the e2e suite boot ONE throwaway QEMU/KVM VM with its own
kernel and systemd, deploy the REAL firewall agent inside it, and prove a
blocked packet from OUTSIDE the VM — the boundary T15 (VM harness) and T16
(enforcement tests) will be built on?

**Verdict: PASSED, twice, ~75 s per run with the base image cached.**

## What was booted

| Item | Value |
|---|---|
| Image | `noble-server-cloudimg-amd64.img` (qcow2, 607 MiB file / 3.5 GiB virtual), cached at `~/.cache/viswall-e2e/vm/`, never committed |
| First download | 32.5 s from cloud-images.ubuntu.com (one-time; both proof runs below reused the cache) |
| Kernel in VM | `6.8.0-155-generic` (the VM's own kernel — not the host's `6.8.0-151-generic`) |
| PID 1 in VM | `systemd` (verified: `ps -p 1 -o comm=`; `cloud-init status` → `status: done`) |
| Resources | 2048 MiB RAM, 2 vCPU, 8 GiB qcow2 overlay on top of the cached base |
| Hypervisor | direct `qemu-system-x86_64 -enable-kvm -cpu host -daemonize` (no libvirt domain — deliberate, see *Teardown choice*) |
| Networking | QEMU user-mode (slirp): `hostfwd tcp:127.0.0.1:<ssh_port>-:22` + `hostfwd tcp:127.0.0.1:<probe_port>-:<probe_port>`, both host ports picked programmatically per run |
| Provisioning | cloud-init NoCloud seed ISO (`cloud-localds`): user `e2e` + per-run ed25519 key + passwordless sudo + apt packages (`nftables iptables curl python3-pip python3-venv`) + a systemd unit `e2e-probe.service` running `python3 -m http.server <probe_port>` |

Direct qemu instead of a libvirt session domain was chosen for one reason:
teardown is provably complete. Killing the pid and removing the run dir IS
the destroy/undefine; there is no second state store (libvirt) that could
leak a domain. `virsh list --all` is asserted to not know the run id.

## How the agent was deployed and started

1. `tar czf - -C services/firewall-service viswall_firewall_agent | ssh … 'cat > /tmp/vw-agent.tgz'` — the agent code ships **unmodified** from the working tree, extracted to `/opt/viswall/` (same path the agent Dockerfile uses).
2. Deps in a venv: `python3 -m venv /opt/viswall/venv && venv/bin/pip install fastapi uvicorn pydantic` — the same three deps as the agent Dockerfile, but via venv: the cloud image (unlike the `ubuntu:24.04` container base) ships a debian `typing_extensions` without a RECORD file, and `pip3 install --break-system-packages` dies with "Cannot uninstall typing_extensions".
3. systemd unit `/etc/systemd/system/viswall-firewall.service`: `ExecStart=/opt/viswall/venv/bin/python3 -u -m viswall_firewall_agent`, `Environment=VALIDATION_MODE=0 INSTANCE_API_KEY=<per-run random> AGENT_HOST=127.0.0.1 FIREWALL_AGENT_PORT=8081`, `Restart=on-failure`. `VALIDATION_MODE=0` is the enforcement setting — the agent's `_validation_mode()` treats only the literal `"1"` as render-only, and `GET /firewall/status` confirmed `validation_mode: false`.
4. The agent runs as root against the VM's own systemd/netfilter; its control API is driven over SSH from the VM's loopback (which the viswall input chain always accepts via `iif "lo" accept`).

## The exact rule and the API call that applied it

`POST http://127.0.0.1:8081/firewall/apply` with header `X-Instance-Key: <per-run key>` and body (gateway row contract, one user rule only):

```json
{
  "interfaces": [],
  "rules": [{
    "id": 1,
    "name": "e2e-block-probe",
    "action": "drop",
    "service_protocol": "tcp",
    "service_ports": "44153",
    "log_enabled": true,
    "order_index": 0
  }],
  "nat_rules": [],
  "routing_rules": []
}
```

Response: `{"applied": true, "validation_mode": false, "errors": []}`.
The probe port is deliberately chosen outside the agent's always-open
input ports (22/25/53/80/110/143/443/993/995/51820/21114-21119/8081) so the
ONE drop rule is the only thing that can block that flow.

## nft evidence (inside the VM, after the apply)

`sudo nft list table inet viswall` shows the agent's full rendered ruleset
(policy drop, meters, management accepts …) with the proof rule in the
input chain (run 1, port 44153):

```
chain input {
    type filter hook input priority -200; policy drop;
    ct state established,related accept
    ...
    meta nfproto ipv4 tcp dport { 22, 25, 53, 80, 110, 143, 443, 993, 995, 21114-21119 } accept
    ...
    ip protocol tcp tcp dport 44153 log prefix "[NFT e2e-block-probe]" drop   <-- THE rule
    ct state invalid drop
    log prefix "FIREWALL-DROP: " limit rate 5/minute burst 5 packets drop
}
```

(The full dump is in each run's evidence JSON under `apply.nft_dump`.)

## Before/after probe evidence (THE packet-level assertion)

Probes are real host-side curls through the hostfwd port, bounded by
`--max-time 6` — the *only* fixed wait in the proof, and it is the
measurement itself, not a sleep-based assertion.

| Phase | Command (host) | Result |
|---|---|---|
| before | `curl http://127.0.0.1:44153/` | `HTTP 200`, body `viswall-e2e-probe-ok` (exit 0) |
| after drop rule | same | `curl: (28) Operation timed out after 6002 milliseconds with 0 bytes received` (exit 28 — silent drop, no RST) |
| VM liveness while blocked | `ssh … 'echo vm-alive-$(uname -r)'` | `vm-alive-6.8.0-155-generic`; `systemctl is-active e2e-probe` → `active` |
| control re-apply | `POST /firewall/apply` with ONE **accept** rule for the same port, then curl | `HTTP 200` again |

The control re-apply matters because the input chain's *policy* is also
`drop`: a skeptic could claim the port was blocked by policy, not by the
rule. Re-applying with a single accept rule (same everything else) and
seeing HTTP 200 again proves enforcement follows the applied user rules —
and together with the SSH-liveness check proves the blocked flow was the
firewall, not a dead VM.

## Timings (run 1 / run 2)

| Phase | run `…a878` | run `…ab7a` |
|---|---|---|
| per-run artifacts (overlay, seed, key) | 0.0 s | 0.0 s |
| boot to probe-server-up (incl. cloud-init apt) | 50.9 s | 47.3 s |
| VM facts (kernel, PID 1, clean-boundary check) | 2.3 s | 2.2 s |
| agent deploy (tar + venv pip + unit + health gate) | 14.5 s | 14.4 s |
| baseline probe | 0.2 s | 0.2 s |
| apply ONE drop rule + nft assert | 0.7 s | 0.6 s |
| blocked probe (curl --max-time 6) | 6.5 s | 6.5 s |
| control accept re-apply + probe | 0.3 s | 0.3 s |
| teardown | 0.6 s | 1.1 s |
| **total** | **76.3 s** | **73.0 s** |

Target was < 5 min after the base image is cached — met with 4× headroom.
Both runs are consecutive, each with a fresh VM identity, fresh overlay,
fresh ssh key and fresh host ports; the only reused state is the cached
base image. Evidence JSONs: `tests/e2e/runs/vm-bp-20261219T031526-a878.evidence.json`,
`tests/e2e/runs/vm-bp-20261219T031704-ab7a.evidence.json` (gitignored, like
all of `runs/`).

## Teardown proof (after both runs)

```
$ virsh list --all
 Id   Name              State
 -    ArcaOS            shut off      (pre-existing, unrelated)
 -    ... 6 more pre-existing shut-off domains ...
$ pgrep -af qemu-system            -> no output
$ pgrep -af vm-bp                  -> no output
$ ls tests/e2e/runs | grep vm-bp   -> only the two 5 KiB evidence JSONs
```

Each run's finally-block: SIGTERM → bounded 20 s wait → SIGKILL → bounded
10 s wait on the qemu pid, then asserts (a) no `qemu-system` process whose
command line references the run id, (b) `virsh list --all` does not know
the run id, (c) the run dir (overlay, seed ISO, both ssh keys, serial log,
pidfile) is gone. Only the cached base image (~/.cache) and the evidence
JSON survive. A FAILED run keeps the run dir on purpose (diagnostics) but
still kills the VM process — verified live during development: three
failed attempts each left zero qemu processes behind.

## What remains unproven / risks

- **Jenkins host resources**: the proof ran on the workstation (75 GiB free
  RAM). The Jenkins build node has ~10 GiB free RAM / 32 GiB disk
  (vm-tier-feasibility.md). The script's `--memory 1536 --smp 1` flags
  exist for that box, but the proof was NOT run there — the 2048 MiB/2 vCPU
  default needs re-verification on the Jenkins host before T15 relies on it.
- **Parallel VMs**: exactly one VM per run is proven. Concurrent runs
  (port picking has a small TOCTOU window, slirp is per-process) are
  untested — T15 must serialize VM runs or make port claiming atomic.
- **QEMU user-mode networking only**: hostfwd on 127.0.0.1 proves
  host→VM enforcement. Multi-VM topologies (VM→VM, bridge networking,
  forward-chain rules between VMs) are unproven.
- **One rule, one port, input chain**: a single tcp dport drop + accept
  pair on input. NAT, QoS, routing_rules, the forward chain, the blacklist
  `/block` endpoint and rollback were all exercised at zero depth (the
  apply pipeline runs them — snapshot, routing no-op — but their effects
  are not asserted). That is T16's scope.
- **Ubuntu mirror availability**: cloud-init apt (and the venv pip) need
  outbound network from the VM through slirp; an offline CI agent would
  need a mirror or a pre-baked image (T15 decision).
- **DNS race in slirp** never bit us across 2 runs + 3 dev runs, but apt
  inside user-mode networking is the flakiest known link; the boot gate
  (300 s deadline, fail loud with serial.log tail) covers it.

## Debugging notes worth keeping (cost real time this session)

- The host ssh-agent offered its many keys first and the VM's sshd hit
  MaxAuthTries before the per-run key → fixed with `-o IdentitiesOnly=yes`.
- The workstation's `tests/e2e/runs/` tree carries **default ACLs** that
  widen ssh-keygen's 0600 key to 0640 → ssh refuses the key ("bad
  permissions") → fixed with an explicit `key_path.chmod(0o600)`.
- `sudo -n a && b` over ssh runs `b` unprivileged (sudo covers only the
  first simple command) → `VMSession.sudo` wraps commands in
  `sudo -n bash -c`.

## Reproduce

```bash
# first run downloads the image once (~32 s) into ~/.cache/viswall-e2e/vm
python3 tests/e2e/vm/boundary_proof.py            # full proof, exits 0 only on success
python3 tests/e2e/vm/boundary_proof.py --keep     # keep VM + run dir for debugging
```

Stdlib-only Python (3.10+), no host-side installs, no pytest collection
(the offline suite `pytest tests/e2e -m "not container"` stays untouched:
131 passed after adding the script).
