"""Per-run environment generation for the E2E runner (run_e2e.sh).

Owns the answer to "what environment does one isolated E2E run need":
a unique compose project name, unique bridge subnets (so concurrent runs
never collide with each other or with the host's existing networks),
generated throwaway credentials for every `:?` variable the compose files
require, and the first-boot admin the api-gateway bootstrap reads.

The output is a flat ``KEY=VALUE`` mapping whose values are safe both for
docker compose ``--env-file`` and for bash ``source`` (charset
[A-Za-z0-9:/._-], no quoting) — the runner relies on that duality.

Subnets are derived from sha256(run_id:subnets:salt); pass the host's
existing network subnets as ``avoid_subnets`` and the derivation rotates
through salted hashes until it finds a free pair (64 attempts, then a
typed error). IPv6 picks hex-only ULA /64s — never reuse a word like
"viswall" in a v6 subnet.
"""
from __future__ import annotations

import hashlib
import ipaddress
import secrets
import sys
import time
from pathlib import Path

_SALT_ATTEMPTS = 64
_V4_TEMPLATE = "172.{second}.{third}.0/24"
# 172.16-172.29: outside docker's default address pool (172.17-172.31
# auto-allocation space) while staying in RFC1918 space.
_V4_SECOND_RANGE = range(16, 30)


class EnvGenError(Exception):
    """No free subnet pair could be derived for this run."""


def new_run_id() -> str:
    """A fresh lowercase run id: UTC timestamp + 4 hex chars (compose-safe)."""
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    return f"{stamp}-{secrets.token_hex(2)}"


def _derive_subnets(run_id: str, salt: int) -> tuple[str, str]:
    digest = hashlib.sha256(f"{run_id}:subnets:{salt}".encode()).digest()
    second = _V4_SECOND_RANGE[digest[0] % len(_V4_SECOND_RANGE)]
    third = digest[1]
    v4 = _V4_TEMPLATE.format(second=second, third=third)
    v6_word = (digest[2] << 8) | digest[3]
    if v6_word in (0x0000, 0x0042):  # fd00::/64 and the stack default fd00:42::/64
        v6_word += 1
    v6 = f"fd00:{v6_word:04x}::/64"
    return v4, v6


def generate_run_env(
    run_id: str,
    run_dir: Path | None = None,
    avoid_subnets: tuple[str, ...] | list[str] = (),
) -> dict[str, str]:
    """Generate one run's environment (see module docstring).

    ``run_dir`` (absolute) feeds LETSENCRYPT_LIVE, whose fullchain.pem /
    privkey.pem the runner generates and the mail-service bind-mounts.
    Raises EnvGenError when every salted subnet candidate overlaps an
    ``avoid_subnets`` entry.
    """
    taken = [ipaddress.ip_network(net, strict=False) for net in avoid_subnets]
    for salt in range(_SALT_ATTEMPTS):
        v4, v6 = _derive_subnets(run_id, salt)
        nets = [ipaddress.ip_network(v4), ipaddress.ip_network(v6)]
        if not any(net.overlaps(other) for net in nets for other in taken):
            break
    else:
        raise EnvGenError(
            f"no free /24 + ULA /64 pair for run {run_id} after "
            f"{_SALT_ATTEMPTS} attempts (avoided: {list(avoid_subnets)})"
        )

    domain = f"vw-e2e-{run_id.split('-')[-1]}.invalid"
    project = f"vw-e2e-{run_id}"
    certs_dir = Path(run_dir) / "certs" if run_dir else Path("certs")
    return {
        "COMPOSE_PROJECT_NAME": project,
        "VISWALL_V4_SUBNET": v4,
        "IPV6_SUBNET": v6,
        "METRICS_INTERVAL": "2",
        "DB_PASSWORD": secrets.token_hex(12),
        "JWT_SECRET_KEY": secrets.token_hex(32),
        "CORS_ORIGINS": f"https://{domain}",
        "DOMAIN": domain,
        "LETSENCRYPT_EMAIL": f"e2e@{domain}",
        "LETSENCRYPT_LIVE": str(certs_dir),
        "GRAFANA_PASSWORD": secrets.token_hex(12),
        "ADMIN_USERNAME": "e2e-admin",
        "ADMIN_PASSWORD": secrets.token_urlsafe(18),
        "ADMIN_EMAIL": f"e2e-admin@{domain}",
        "INSTANCE_API_KEY": secrets.token_hex(16),
        "MAIL_DATA_VOLUME": f"{project}-mail-data",
        # dns-service publishes on a host port the runner reserves; 53 would
        # fight systemd-resolved on every workstation.
        "DNS_PUBLISH_ADDR": "127.0.0.1",
        "DNS_PUBLISH_PORT": "5353",
    }


def write_env_file(path: Path, env: dict[str, str]) -> Path:
    """Write the run's env file (KEY=VALUE, docker --env-file / bash source safe)."""
    lines = [f"{key}={value}" for key, value in env.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "new-id":
        print(new_run_id())
        return 0
    if len(argv) >= 4 and argv[1] == "write":
        run_dir, run_id = Path(argv[2]).resolve(), argv[3]
        avoid: tuple[str, ...] = ()
        if "--avoid" in argv:
            raw = argv[argv.index("--avoid") + 1]
            avoid = tuple(net for net in raw.split(",") if net)
        env = generate_run_env(run_id, run_dir=run_dir, avoid_subnets=avoid)
        write_env_file(run_dir / "env", env)
        return 0
    print(
        "usage: env_gen.py new-id | env_gen.py write <run_dir> <run_id>"
        " [--avoid <comma-separated cidrs>]",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
