#!/usr/bin/env python3
# allow: SIZE_OK — one sequential self-test pipeline over the shared two-VM
# fixture (handles, agents, snapshots, teardown): the phases prove one story
# (concurrency → isolation → snapshot/rollback → teardown), not independent
# decisions.
"""T15 self-test for tests/e2e/vm/vm_factory.py — run it headless, for real.

Proves, on this host with KVM and the cached noble cloud image:

1. CONCURRENCY: two VMs created in parallel threads (both boot at the
   same time, port claiming races for real) — both SSH-reachable, both
   probe servers answering, disjoint run dirs / ssh ports / host ports.
2. ISOLATION: a rule applied through the agent on VM A appears in A's
   `nft list table inet viswall` and leaves B's table untouched — and
   vice versa.
3. EXTRA HOSTFWD: a guest port forwarded via ``create(extra_ports=...)``
   answers a host curl through ``vm.host_port(guest)``.
4. SNAPSHOT/ROLLBACK (the literal T15 sequence): snapshot at a clean
   boundary (no table) → apply a rule (table present, differs) →
   rollback → table absent again, byte-identical to the snapshot text.
   Plus the stronger variant: apply ruleset B1 → snapshot → apply a
   different ruleset B2 (table differs) → rollback → table BYTE-IDENTICAL
   to the snapshot-time text (sha256 evidence printed), and a /var/tmp
   marker written before the snapshot is restored by the disk revert.
5. TEARDOWN: destroy() leaves zero qemu processes referencing either run
   id, removes both run dirs entirely; only the cached base image and a
   small evidence JSON remain.

Prints per-phase timings and a PASS summary; exit 0 only on success.
NOT a pytest module (see vm_factory.py: offline selection stays
``-m "not container and not vm"`` — this needs KVM and ~4 GiB RAM).

Usage:
  python3 tests/e2e/vm/factory_selftest.py            # defaults 2048x2, ~3-5 min
  python3 tests/e2e/vm/factory_selftest.py --memory 1536 --smp 1   # Jenkins box
"""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vm_factory import (  # noqa: E402 (script dir import)
    ALWAYS_OPEN_GUEST_PORTS,
    VmFactory,
    VmFactoryError,
    VmHandle,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNS_DIR = REPO_ROOT / "tests" / "e2e" / "runs"
#: Deterministic rule/probe ports, asserted at runtime to stay outside the
#: agent's always-open set and away from the VMs' random probe ports.
PORT_RULE_A = 41010
PORT_RULE_B1 = 41011
PORT_RULE_B2 = 41012
PORT_EXTRA_GUEST = 4199


def gw_rule(rule_id: int, name: str, action: str, port: int) -> dict:
    """One rule in the gateway row contract POST /firewall/apply expects."""
    return {
        "id": rule_id,
        "name": name,
        "action": action,
        "service_protocol": "tcp",
        "service_ports": str(port),
        "log_enabled": True,
        "order_index": 0,
    }


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def host_curl(port: int, max_time: float = 6.0) -> tuple:
    proc = subprocess.run(
        ["curl", "-sS", "--max-time", str(int(max_time)), "-w", "\n%{http_code}",
         f"http://127.0.0.1:{port}/"],
        capture_output=True, text=True, check=False,
    )
    lines = (proc.stdout or "").rsplit("\n", 1)
    return proc.returncode, (lines[1].strip() if len(lines) == 2 else ""), lines[0]


_T0 = time.monotonic()
_CLOCK = {"t": time.monotonic()}
_TIMINGS: dict = {}


def mark(phase: str) -> None:
    now = time.monotonic()
    _TIMINGS[phase] = now - _CLOCK["t"]
    _CLOCK["t"] = now
    print(f"[selftest {int(_TIMINGS[phase])}s] phase done: {phase}", flush=True)


def log(msg: str) -> None:
    print(f"[selftest] {msg}", flush=True)


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise VmFactoryError(msg)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--memory", type=int, default=2048)
    parser.add_argument("--smp", type=int, default=2)
    args = parser.parse_args()

    stamp = f"{datetime.now():%Y%m%dT%H%M%S}-{secrets.token_hex(2)}"
    work_root = RUNS_DIR / f"vm-selftest-{stamp}"
    factory = VmFactory(work_root=work_root, memory_mib=args.memory,
                        smp=args.smp, keep_on_failure=True)
    evidence = {
        "run_id": stamp,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "vm_config": {"memory_mib": args.memory, "smp": args.smp},
        "timings": _TIMINGS,
    }
    handles: list[VmHandle] = []
    ok = False
    try:
        factory.preflight()
        factory.ensure_base_image()
        log(f"work root {work_root} (gitignored; base image cached)")

        # ---- 1. two VMs created CONCURRENTLY (threads race the port claim)
        outcome: dict = {}

        def worker(tag: str, extra: tuple) -> None:
            try:
                vm = factory.create(extra_ports=extra)
                agent = vm.deploy_firewall_agent()
                outcome[tag] = ("ok", vm, agent)
            except BaseException as exc:  # reported by the main thread
                outcome[tag] = ("err", exc, None)

        threads = [
            threading.Thread(target=worker, args=("a", (PORT_EXTRA_GUEST,))),
            threading.Thread(target=worker, args=("b", ())),
        ]
        log("booting TWO VMs concurrently (parallel threads, shared factory)")
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for tag in ("a", "b"):
            check(outcome[tag][0] == "ok",
                  f"concurrent create/deploy of VM {tag} failed: {outcome[tag][1]!r}")
        vm_a, agent_a = outcome["a"][1], outcome["a"][2]
        vm_b, agent_b = outcome["b"][1], outcome["b"][2]
        handles = [vm_a, vm_b]

        for port in (PORT_RULE_A, PORT_RULE_B1, PORT_RULE_B2, PORT_EXTRA_GUEST):
            check(port not in ALWAYS_OPEN_GUEST_PORTS,
                  f"rule port {port} collides with an always-open guest port")
        for vm in handles:
            in_use = {vm.guest_probe_port, *vm.extra_guest_ports}
            check(all(port not in in_use for port in
                      (PORT_RULE_A, PORT_RULE_B1, PORT_RULE_B2)),
                  "rule port collides with a VM probe/extra port")

        check(vm_a.run_dir != vm_b.run_dir, "run dirs collide")
        check(vm_a.ssh_port != vm_b.ssh_port, "ssh ports collide")
        check(vm_a.probe_port != vm_b.probe_port, "probe ports collide")
        check(not (set(vm_a.port_map.values()) & set(vm_b.port_map.values())),
              "forwarded host ports collide between the VMs")
        rc_a, code_a, _ = host_curl(vm_a.probe_port, max_time=6)
        rc_b, code_b, _ = host_curl(vm_b.probe_port, max_time=6)
        check(rc_a == 0 and code_a == "200", f"probe A not reachable: {rc_a} {code_a}")
        check(rc_b == 0 and code_b == "200", f"probe B not reachable: {rc_b} {code_b}")
        evidence["concurrency"] = {
            "vm_a": {"vm_id": vm_a.vm_id, "ssh_port": vm_a.ssh_port,
                     "probe_port": vm_a.probe_port},
            "vm_b": {"vm_id": vm_b.vm_id, "ssh_port": vm_b.ssh_port,
                     "probe_port": vm_b.probe_port},
            "both_probes_http_200": True,
        }
        log(f"concurrent VMs ready and reachable: A ssh={vm_a.ssh_port} "
            f"probe={vm_a.probe_port} | B ssh={vm_b.ssh_port} probe={vm_b.probe_port}")
        mark("concurrent_create")

        # ---- 2. extra hostfwd: guest port served from inside, curled from outside
        vm_a.sudo(
            f"nohup python3 -m http.server {PORT_EXTRA_GUEST} "
            f"--directory /opt/e2e-probe >/dev/null 2>&1 &"
        )
        rc_e, code_e, body_e = "", "", ""
        for _ in range(5):  # bounded bind poll for the in-VM http.server
            rc_e, code_e, body_e = host_curl(vm_a.host_port(PORT_EXTRA_GUEST))
            if rc_e == 0 and code_e == "200":
                break
            time.sleep(1.0)
        check(rc_e == 0 and code_e == "200",
              f"extra hostfwd port not reachable: rc={rc_e} code={code_e}")
        log(f"extra hostfwd guest {PORT_EXTRA_GUEST} -> host "
            f"{vm_a.host_port(PORT_EXTRA_GUEST)}: HTTP {code_e} ({body_e.strip()!r})")
        vm_a.sudo(
            f"pkill -f 'http.server {PORT_EXTRA_GUEST}' || true", check=False
        )
        evidence["extra_hostfwd"] = {
            "guest": PORT_EXTRA_GUEST, "host": vm_a.host_port(PORT_EXTRA_GUEST),
            "http_code": code_e,
        }
        mark("extra_hostfwd")

        # ---- 3. literal sequence: snapshot at clean boundary → apply → differs → rollback
        clean_text = vm_b.snapshot("clean")
        check(clean_text == "", "table inet viswall not absent at the clean snapshot")
        agent_b.apply_ruleset([gw_rule(1, "e2e-vm-b1", "drop", PORT_RULE_B1)])
        t_b1 = vm_b.nft_table()
        check(t_b1 != clean_text and "e2e-vm-b1" in t_b1,
              "table after apply does not carry the rule / did not change")
        restored_clean = vm_b.rollback("clean")
        check(restored_clean == clean_text,
              "rollback(clean) did not restore the absent-table state")
        log("literal sequence proven: snapshot(no table) → apply rule → table "
            f"present ({len(t_b1)} bytes) → rollback → table absent again")
        evidence["rollback_clean"] = {
            "snapshot_text_len": len(clean_text),
            "after_apply_len": len(t_b1),
            "after_rollback_len": len(restored_clean),
        }
        mark("snapshot_rollback_clean")

        # ---- 4. isolation: A's rule affects only A; B's rule affects only B
        agent_a.apply_ruleset([gw_rule(1, "e2e-vm-a", "drop", PORT_RULE_A)])
        t_a = vm_a.nft_table()
        check("e2e-vm-a" in t_a, "A's table does not contain A's rule")
        check(vm_b.nft_table() == "",
              "A's apply leaked into B's table (B should still have none)")
        agent_b.apply_ruleset([gw_rule(1, "e2e-vm-b1", "drop", PORT_RULE_B1)])
        t_b1b = vm_b.nft_table()
        check("e2e-vm-b1" in t_b1b, "B's table does not contain B's rule")
        check("e2e-vm-b1" not in vm_a.nft_table(),
              "B's apply leaked into A's table")
        log("isolation proven: A's rule only in A's table, B's rule only in B's")
        evidence["isolation"] = {
            "a_table_sha": sha(t_a), "b_table_sha": sha(t_b1b),
            "a_rule_in_a": "e2e-vm-a" in t_a,
            "b_rule_in_b": "e2e-vm-b1" in t_b1b,
            "cross_leak": False,
        }
        mark("isolation")

        # ---- 5. strong snapshot/rollback: byte-identical table + disk revert
        marker = f"/var/tmp/vm-selftest-marker-{stamp}"
        marker_text = f"marker-{secrets.token_hex(8)}"
        vm_b.sudo(f"printf '%s' {marker_text!r} > {marker}")
        snap_text = vm_b.snapshot("rules-b1")
        check("e2e-vm-b1" in snap_text and "e2e-vm-b" in snap_text,
              "snapshot-time table does not contain B1")
        check(vm_b.sudo(f"cat {marker}", check=False).stdout == marker_text,
              "marker not on disk before the snapshot")

        agent_b.apply_ruleset([gw_rule(2, "e2e-vm-b2", "drop", PORT_RULE_B2)])
        t_b2 = vm_b.nft_table()
        check(t_b2 != snap_text and "e2e-vm-b2" in t_b2 and "e2e-vm-b1" not in t_b2,
              "mutated table does not differ as expected")
        vm_b.sudo(f"rm -f {marker}")
        check(vm_b.sudo(f"test -e {marker}", check=False).returncode != 0,
              "marker still present after deletion (mutation failed)")

        restored = vm_b.rollback("rules-b1")
        check(restored == snap_text,
              "rollback did not restore the byte-identical table "
              f"({len(snap_text)} vs {len(restored)} bytes)")
        check(vm_b.sudo(f"cat {marker}", check=False).stdout == marker_text,
              "disk revert did not restore the /var/tmp marker")
        log(f"strong rollback proven: table byte-identical "
            f"(sha {sha(snap_text)} == sha {sha(restored)}, "
            f"{len(snap_text)} bytes) and disk marker restored")
        evidence["rollback_rules"] = {
            "snapshot_sha": sha(snap_text),
            "after_mutation_sha": sha(t_b2),
            "after_rollback_sha": sha(restored),
            "bytes": len(snap_text),
            "disk_marker_restored": True,
        }
        mark("snapshot_rollback_rules")

        ok = True
    finally:
        # ---- 6. teardown guarantee (always runs; failure keeps the run dirs)
        t = time.monotonic()
        for vm in handles:
            vm.destroy(keep_dir=not ok)
        qemu_lines = subprocess.run(["pgrep", "-af", "qemu-system"],
                                    capture_output=True, text=True,
                                    check=False).stdout
        leftovers = [ln for ln in qemu_lines.splitlines()
                     if any(vm.vm_id in ln for vm in handles)]
        check(not leftovers, f"qemu leftovers after teardown: {leftovers}")
        if ok:
            dirs_left = [str(vm.run_dir) for vm in handles if vm.run_dir.exists()]
            check(not dirs_left, f"run dirs survived teardown: {dirs_left}")
            check(not any(work_root.iterdir()),
                  "work root should be empty after teardown")
            if work_root.exists():
                work_root.rmdir()
            log(f"teardown in {time.monotonic() - t:.1f}s: zero qemu processes "
                "for either run id, run dirs removed, work root empty")
        else:
            log(f"teardown: VMs killed, run dirs kept for diagnostics "
                f"under {work_root}/")
        _TIMINGS["teardown"] = time.monotonic() - t
        evidence["teardown"] = {
            "qemu_leftovers": len(leftovers),
            "run_dirs_kept_for_diagnostics": not ok,
            "work_root": str(work_root),
        }

    evidence["result"] = "PASSED" if ok else "FAILED"
    evidence["finished_at"] = datetime.now(timezone.utc).isoformat()
    evidence_path = RUNS_DIR / f"vm-selftest-{stamp}.evidence.json"
    evidence_path.write_text(json.dumps(evidence, indent=2) + "\n")
    if not ok:
        print(f"[selftest] FAILED (diagnostics under {work_root}/)", file=sys.stderr)
        return 1

    total = time.monotonic() - _T0
    print(
        f"\n================ VM FACTORY SELF-TEST: PASSED ================\n"
        f"concurrency : two VMs booted in parallel threads, disjoint run dirs /\n"
        f"              ssh ports / forwarded ports; both probes HTTP 200\n"
        f"isolation   : A's rule only in A's table, B's rule only in B's\n"
        f"extra hostfwd: guest {PORT_EXTRA_GUEST} -> host "
        f"{evidence['extra_hostfwd']['host']}: HTTP 200 from outside the VM\n"
        f"rollback    : clean sequence (absent -> rule -> absent) AND byte-identical\n"
        f"              ruleset rollback (sha {evidence['rollback_rules']['snapshot_sha']}, "
        f"{evidence['rollback_rules']['bytes']} bytes) + disk marker restored\n"
        f"teardown    : zero qemu processes / run dirs removed / work root empty\n"
        f"timings     : " + ", ".join(f"{k}={v:.1f}s" for k, v in _TIMINGS.items()) + "\n"
        f"total       : {total:.1f}s\n"
        f"evidence    : {evidence_path}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except VmFactoryError as exc:
        print(f"[selftest FATAL] {exc}", file=sys.stderr)
        sys.exit(1)
