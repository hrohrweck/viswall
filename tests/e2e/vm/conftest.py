"""Session fixtures for the vm-tier enforcement tests (T16).

ONE VM per pytest session: `vm_factory.create()` boots it from the cached
noble cloud image (own kernel, systemd PID 1, own netfilter), and the
context manager destroys it — qemu killed, run dir removed — even when a
test fails. The one-VM-at-a-time resource rule (tests/e2e/README.md) is
structural here: pytest runs the enforcement modules sequentially and the
session scope serializes them onto this single VM.

Each module applies its own ruleset through the agent (`/firewall/apply`
replaces `table inet viswall` wholesale), so cross-module state is
replaced, never accumulated.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vm_factory import VmFactory  # noqa: E402 (script dir import)

#: Guest ports forwarded for the enforcement probes — every one outside
#: vm_factory.ALWAYS_OPEN_GUEST_PORTS so a test rule is the only thing
#: that can open or block it. Modules reference their own constant;
#: a mismatch fails loudly in ``vm.host_port()`` with the forwarded list.
FIREWALL_PROBE_PORT = 41020  # test_enforcement_firewall.py
NAT_FRONT_PORT = 41030       # test_enforcement_nat.py (DNAT front door)


@pytest.fixture(scope="session")
def e2e_vm():
    """One disposable VM for the whole session; destroyed on teardown."""
    factory = VmFactory()
    with factory.create(
        extra_ports=(FIREWALL_PROBE_PORT, NAT_FRONT_PORT)
    ) as vm:
        yield vm
