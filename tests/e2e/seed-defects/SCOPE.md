# SCOPE records from the E2E work

Named scope decisions — deliberately NOT defects (nothing here is broken
behavior; it is coverage the suite does not attempt, with a reason). The
dhcp record mirrors `manifest.yaml` (`gap: true`); the others have no
manifest entry yet. Agent-side packet-level enforcement for firewall,
nat, qos and vpn is now covered by the vm tier
(`tests/e2e/vm/test_enforcement_*.py`, manifest `enforcement: true`) —
the records below are the capabilities whose enforcement is still NOT
exercised anywhere: dhcp (no runtime), sogo (no lane) and the
node-agent's host interface apply.

## SCOPE-dhcp — no dhcp-service runtime

- Status: e2e-tier gap only. Since PR (issue #107): `services/dhcp-service/tests/` covers the Kea rendering, lease CSV parsing, release, apply gating and the agent API at unit level; what remains untested is the live agent (no compose runtime — the service is still commented out of `deployments/docker/docker-compose.yml`).
- Why: `dhcp-service` is fully commented out of
  `deployments/docker/docker-compose.yml` — no build, no runtime, nothing to
  point an e2e test at (the manifest record carries an empty service list for
  exactly this reason). `tests/e2e/test_dhcp_placeholder.py` exists only so
  collection and manifest validation stay consistent. The Kea models and
  gateway CRUD exist, so any live test would need the agent running.
- What would unblock it: wire `dhcp-service` back into compose behind a
  profile (like mail-service), then container-tier gateway contract tests
  (subnet/pool/reservation CRUD) can run immediately; daemon-level lease
  checks (67/udp bindings, lease table) stay vm-tier.

## SCOPE-sogo — SOGo groupware has no tests

- Status: untested (no E2E lane, no dedicated offline tests).
- Why: SOGo is a third-party groupware image reached only through nginx
  (`/sogo`), and the E2E web lane parks the `sogo` upstream on loopback — a
  real request would 502 (`tests/e2e/docs/web-parity.md`, "NOT covered").
  CalDAV/CardDAV/ActiveSync behavior is entirely inside the third-party
  container plus the PostgreSQL VIEW over `users`, none of which the
  container-tier stack exercises today.
- What would unblock it: boot the real `sogo` container in a mail-profile
  run, seed one user, and add a small smoke check ( CalDAV PROPFIND +
  `/sogo` HTTP 200 through nginx). Host-level ActiveSync remains a
  post-deploy concern.

## SCOPE-node-agent-apply — host interface apply is vm-tier only

- Status: enforcement untested (the one vm-tier agent surface the vm
  tier does NOT cover); container tier must never exercise it.
- Why: `POST /interfaces/apply` mutates the host — netlink changes and a
  write to `/etc/netplan/60-viswall.yaml` — from a `network_mode: host`,
  `pid: host`, privileged container. Running that in the container tier
  would rewrite the CI/build host's netplan, so the runner refuses vm-tier
  capabilities by design (`lib/run_config.py`, `docs/vm-tier-feasibility.md`).
  The gateway-side API surface and the `try_mode`/`force` guardrails are
  likewise only exercised indirectly.
- What would unblock it: extend the vm tier (the factory in
  `vm/vm_factory.py` now exists — an enforcement test for the node
  agent would deploy it into the same disposable VMs) or an offline
  harness that stubs netlink/netplan so the apply planner's guardrails
  (default-route protection, netplan-presence check) can be
  unit-tested without a host.

## SCOPE-sdk-cli — live SDK/CLI coverage is deliberately narrow

- Status: partial live coverage; limits are intentional.
- Why: the live lanes cover one vertical slice each — Python SDK: instance
  list, firewall rule create/list/delete cycle, 404 error mapping, package
  resolution (`tests/e2e/test_sdk_live.py`); CLI: login, instances list,
  firewall create, auth failure (`tests/e2e/test_cli_live.py`). The other
  SDK/CLI resource classes (nat, dns, vpn, qos, mail, metrics, dhcp) have no
  live SDK/CLI cycle, and the TypeScript SDK has no live lane at all — its
  checks are type-level only. Gateway behavior for those domains IS covered
  by the per-capability API tests, so the gap is SDK/CLI serialization and
  error mapping, not API coverage.
- What would unblock it: extend the live lanes resource-by-resource where a
  defect class is plausible (SDK model mismatches against real responses),
  driven by SDK diff reviews rather than blanket parity; a TS SDK live lane
  would need a Node runtime dependency in the e2e venv, which its
  three-dependency rule currently forbids.
