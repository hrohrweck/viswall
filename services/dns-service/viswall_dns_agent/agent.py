"""Filesystem and BIND-tool integration for the Viswall DNS agent."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from viswall_dns_agent.config import AgentConfig
from viswall_dns_agent.payloads import (
    DNSSECKeyPayload,
    DNSZonePayload,
    DNSServerConfigPayload,
    SignResult,
)
from viswall_dns_agent.render import render_local_text, render_options_text, render_zone_block, render_zone_text

# named.conf* must stay readable by the bind user (mkstemp defaults to 0600).
CONF_FILE_MODE = 0o644


def _read_bytes_or_none(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


class DNSAgent:
    """Writes BIND configuration/zone files and drives named via rndc."""

    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.zones_path = Path(config.zones_dir)
        self.keys_path = Path(config.keys_dir)
        self.named_conf_path = Path(config.named_conf_path)
        self.named_options_path = Path(config.named_options_path)
        self.zones_path.mkdir(parents=True, exist_ok=True)
        self.keys_path.mkdir(parents=True, exist_ok=True)
        # Pre-apply bytes of both conf files, kept for rollback when a
        # subsequent reload fails; None until an apply has succeeded.
        self._conf_backups: Optional[Dict[Path, Optional[bytes]]] = None

    def _zone_file_path(self, zone: DNSZonePayload) -> Path:
        safe_name = zone.name.replace("/", "_").replace("..", "_")
        return self.zones_path / f"zone-{zone.id}-{safe_name}.db"

    def _signed_zone_file_path(self, zone: DNSZonePayload) -> Path:
        return self._zone_file_path(zone).with_suffix(".signed")

    def _zone_keys_dir(self, zone: DNSZonePayload) -> Path:
        path = self.keys_path / f"zone-{zone.id}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_zone_file(self, zone: DNSZonePayload) -> Path:
        zone_path = self._zone_file_path(zone)
        zone_path.write_text(render_zone_text(zone, include_dnssec=False), encoding="utf-8")
        return zone_path

    def write_signed_zone_file(self, zone: DNSZonePayload) -> Path:
        signed_path = self._signed_zone_file_path(zone)
        signed_text = render_zone_text(zone, include_dnssec=True)
        signature_comment = hashlib.sha256(signed_text.encode("utf-8")).hexdigest()
        signed_path.write_text(
            signed_text
            + f"; signed-by-viswall {datetime.utcnow().isoformat()} {signature_comment}\n",
            encoding="utf-8",
        )
        return signed_path

    def _atomic_replace(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.chmod(tmp_name, CONF_FILE_MODE)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def _validate_staged_local(self, local_text: str) -> None:
        """named-checkconf the rendered named.conf.local before it hits disk."""
        with tempfile.TemporaryDirectory(prefix="viswall-dns-stage-") as stage:
            staged = Path(stage) / "named.conf.local"
            staged.write_text(local_text, encoding="utf-8")
            try:
                result = subprocess.run(
                    ["named-checkconf", str(staged)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except FileNotFoundError as exc:
                raise ValueError(
                    "named-checkconf not available; refusing to write BIND configs"
                ) from exc
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(
                f"named-checkconf rejected the staged named.conf.local: {detail}"
            )

    def _validate_staged_zones(self, zone_texts: List[tuple[str, str]]) -> None:
        """named-checkzone each rendered zone file before it hits disk."""
        for zone_name, zone_text in zone_texts:
            with tempfile.TemporaryDirectory(prefix="viswall-dns-stage-") as stage:
                staged = Path(stage) / "zone.db"
                staged.write_text(zone_text, encoding="utf-8")
                try:
                    result = subprocess.run(
                        ["named-checkzone", zone_name, str(staged)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                except FileNotFoundError as exc:
                    raise ValueError(
                        "named-checkzone not available; refusing to write BIND configs"
                    ) from exc
            if result.returncode != 0:
                detail = result.stderr.strip() or result.stdout.strip()
                raise ValueError(
                    f"named-checkzone rejected zone {zone_name}: {detail}"
                )

    def restore_configs(self) -> None:
        """Roll back both conf files to their pre-apply contents."""
        if self._conf_backups is None:
            return
        for path, backup in self._conf_backups.items():
            if backup is None:
                path.unlink(missing_ok=True)
            else:
                self._atomic_replace(path, backup)
        self._conf_backups = None

    def write_configs(self, payload: DNSServerConfigPayload) -> None:
        """Render, validate with named-checkconf/named-checkzone, then
        atomically write the zone files and both conf files.

        Slave zones get a conf block only: BIND populates their .db by AXFR
        from the master, and a pre-written file carrying our serial would
        defer that transfer. A config the checkers reject (or that cannot be
        checked) never reaches disk — conf files or zone .db files, which
        the old config serves; previous conf bytes are kept for rollback on
        reload failure.
        """
        for zone in payload.zones:
            if zone.dnssec_enabled:
                raise ValueError(
                    f"DNSSEC signing is not implemented (zone {zone.name})"
                )

        key_map = {key.id: key.name for key in payload.tsig_keys if key.is_active}

        zone_blocks: List[str] = []
        zone_files: List[tuple[Path, str]] = []
        zone_checks: List[tuple[str, str]] = []
        for zone in payload.zones:
            if not zone.enabled:
                continue

            tsig_key_name = (
                key_map.get(zone.transfer_tsig_key_id)
                if zone.transfer_tsig_key_id is not None
                else None
            )

            zone_file = self._zone_file_path(zone)
            if zone.zone_type != "slave":
                zone_text = render_zone_text(zone, include_dnssec=False)
                zone_files.append((zone_file, zone_text))
                # checkzone refuses header-only files (no NS records), and a
                # record-less render carries no user-controlled rdata.
                if zone.records:
                    zone_checks.append((zone.name, zone_text))

            zone_blocks.append(
                render_zone_block(zone, str(zone_file), tsig_key_name)
            )

        options_text = render_options_text(payload)
        local_text = render_local_text(payload, zone_blocks)

        self._conf_backups = None
        self._validate_staged_local(local_text)
        self._validate_staged_zones(zone_checks)

        for zone_file, zone_text in zone_files:
            self._atomic_replace(zone_file, zone_text.encode("utf-8"))

        self._conf_backups = {
            self.named_options_path: _read_bytes_or_none(self.named_options_path),
            self.named_conf_path: _read_bytes_or_none(self.named_conf_path),
        }
        self._atomic_replace(
            self.named_options_path, options_text.encode("utf-8")
        )
        self._atomic_replace(self.named_conf_path, local_text.encode("utf-8"))

    # ------------------------------------------------------------------
    # TSIG / DNSSEC material (DNSSEC material remains synthetic upstream;
    # keep zones dnssec_enabled=false until real signing lands)
    # ------------------------------------------------------------------

    def generate_tsig_secret(self, algorithm: str = "hmac-sha256") -> str:
        if algorithm not in {"hmac-sha256", "hmac-sha512"}:
            raise ValueError("Unsupported TSIG algorithm")
        size = 32 if algorithm == "hmac-sha256" else 64
        return base64.b64encode(secrets.token_bytes(size)).decode("ascii")

    def _digest_text(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _generate_dnskey_text(self, zone: DNSZonePayload, key_type: str, key_size: int) -> str:
        digest = self._digest_text(
            f"{zone.id}:{zone.name}:{key_type}:{key_size}:{secrets.token_hex(16)}"
        )
        blob = base64.b64encode(digest.encode("ascii")).decode("ascii")
        return f"{zone.name}. 3600 IN DNSKEY 257 3 13 {blob}"

    def _generate_key_tag(self, zone: DNSZonePayload, key_type: str, key_size: int) -> int:
        # Key tags are 16-bit identifiers rather than secrets, but draw them
        # from the CSPRNG so no Mersenne-Twister state is shared with the
        # TSIG secret generation above.
        return secrets.randbelow(64511) + 1024

    def _build_ds_record(self, zone: DNSZonePayload, key_tag: int, digest: str) -> str:
        digest_hex = hashlib.sha256(digest.encode("utf-8")).hexdigest()
        return f"{zone.name}. IN DS {key_tag} 13 2 {digest_hex.upper()}"

    def _write_dnssec_material(
        self,
        zone: DNSZonePayload,
        key_type: str,
        algorithm: str,
        key_size: int,
    ) -> DNSSECKeyPayload:
        zone_key_dir = self._zone_keys_dir(zone)
        key_tag = self._generate_key_tag(zone, key_type, key_size)
        key_base = f"K{zone.name}.+013+{key_tag}"

        public_key_path = zone_key_dir / f"{key_base}.key"
        private_key_path = zone_key_dir / f"{key_base}.private"

        dnskey_text = self._generate_dnskey_text(zone, key_type, key_size)

        private_blob = base64.b64encode(secrets.token_bytes(48)).decode("ascii")
        private_body = (
            "Private-key-format: v1.3\n"
            f"Algorithm: 13 ({algorithm})\n"
            f"Key: {private_blob}\n"
            f"Created: {datetime.utcnow().strftime('%Y%m%d%H%M%S')}\n"
        )

        public_key_path.write_text(dnskey_text + "\n", encoding="utf-8")
        private_key_path.write_text(private_body, encoding="utf-8")

        ds_record = (
            self._build_ds_record(zone, key_tag, dnskey_text)
            if key_type == "KSK"
            else None
        )

        return DNSSECKeyPayload(
            id=0,
            key_type=key_type,
            algorithm=algorithm,
            key_size=key_size,
            key_tag=key_tag,
            public_key_path=str(public_key_path),
            private_key_path=str(private_key_path),
            public_dnskey=dnskey_text,
            ds_record=ds_record,
            is_active=True,
        )

    def sign_zone(self, zone: DNSZonePayload) -> SignResult:
        unsigned_path = self.write_zone_file(zone)
        ksk = self._write_dnssec_material(
            zone=zone,
            key_type="KSK",
            algorithm=zone.dnssec_algorithm,
            key_size=zone.dnssec_ksk_size,
        )
        zsk = self._write_dnssec_material(
            zone=zone,
            key_type="ZSK",
            algorithm=zone.dnssec_algorithm,
            key_size=zone.dnssec_zsk_size,
        )
        zone.dnssec_keys = [ksk, zsk]
        signed_path = self.write_signed_zone_file(zone)

        if self.config.allow_commands:
            subprocess.run(
                ["named-checkzone", zone.name, str(unsigned_path)], check=False
            )
            subprocess.run(
                ["named-checkzone", zone.name, str(signed_path)], check=False
            )

        return SignResult(
            success=True,
            zone_id=zone.id,
            zone_name=zone.name,
            ksk=ksk,
            zsk=zsk,
            updated_at=datetime.utcnow(),
        )

    # ------------------------------------------------------------------
    # named control (gated by DNS_AGENT_ALLOW_COMMANDS)
    # ------------------------------------------------------------------

    def _run(self, args: List[str]) -> Dict[str, Any]:
        if not self.config.allow_commands:
            return {"skipped": True, "command": args}
        result = subprocess.run(args, capture_output=True, text=True, check=False)
        return {
            "skipped": False,
            "command": args,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }

    def reload_bind(self) -> Dict[str, Any]:
        return self._run(["rndc", "reload"])

    def bind_status(self) -> Dict[str, Any]:
        return self._run(["rndc", "status"])
