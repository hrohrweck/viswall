"""Pydantic payload models shared with the viswall api-gateway DNS dispatch.

These models are the agent's trust boundary: every field is rendered
verbatim into BIND configuration files (see render.py), so names,
addresses and record rdata are validated here before any file write.
"""

from __future__ import annotations

import base64
import ipaddress
import re
from datetime import datetime

from pydantic import BaseModel, Field, field_validator, model_validator

# Record types the renderer emits (mirrors shared.schemas.DNSRecordType).
SUPPORTED_RECORD_TYPES = frozenset(
    {"A", "AAAA", "CAA", "CNAME", "DNSKEY", "DS", "MX", "NS", "PTR", "SOA", "SRV", "TXT"}
)
SUPPORTED_ZONE_TYPES = frozenset({"master", "slave", "forward", "stub"})

_HOSTNAME_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
# Record owner labels may carry underscores (_dmarc, _sip._tcp, mail._domainkey).
_RECORD_LABEL = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?$")
# Characters that break out of unquoted rdata / zone-file syntax.
_FORBIDDEN_RDATA_CHARS = ("\r", "\n", '"', ";", "(", ")")
# CAA rdata legitimately contains quotes ("0 issue \"letsencrypt.org\"") and
# render.py emits it verbatim; quotes alone cannot inject while \r, \n, ;, (
# and ) stay banned.
_FORBIDDEN_RDATA_CHARS_CAA = ("\r", "\n", ";", "(", ")")
# TSIG algorithms the agent accepts (same set generate_tsig_secret produces).
TSIG_ALGORITHMS = frozenset({"hmac-sha256", "hmac-sha512"})


def _require_domain_name(value: str) -> str:
    if not value or len(value) > 253 or value.startswith(".") or value.endswith("."):
        raise ValueError(f"invalid domain name: {value!r}")
    for label in value.split("."):
        if not _HOSTNAME_LABEL.match(label):
            raise ValueError(f"invalid domain name label {label!r} in {value!r}")
    return value


def _require_record_name(value: str) -> str:
    if value == "@":
        return value
    stripped = value[:-1] if value.endswith(".") else value
    if not stripped or len(value) > 254:
        raise ValueError(f"invalid record name: {value!r}")
    for label in stripped.split("."):
        if not _RECORD_LABEL.match(label):
            raise ValueError(f"invalid record name label {label!r} in {value!r}")
    return value


def _require_ip_or_cidr(value: str) -> str:
    try:
        ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise ValueError(f"invalid IP address or CIDR: {value!r}") from exc
    return value


def _require_listening_address(value: str) -> str:
    # render.py tolerates a %scope suffix (IPv6 link-local).
    try:
        ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError as exc:
        raise ValueError(f"invalid listening address: {value!r}") from exc
    return value


def _require_master_address(value: str) -> str:
    host, port, has_port = value, "", False
    if value.startswith("["):  # [IPv6]:port
        end = value.find("]")
        rest = value[end + 1 :]
        if end == -1 or (rest and not rest.startswith(":")):
            raise ValueError(f"invalid master server address: {value!r}")
        host, port, has_port = value[1:end], rest[1:], bool(rest)
    elif value.count(":") == 1:  # host:port — bare IPv6 carries several colons
        host, port, has_port = (*value.split(":", 1), True)
    if has_port and not (port.isdigit() and 1 <= int(port) <= 65535):
        raise ValueError(f"invalid master server port: {value!r}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        _require_domain_name(host)
    return value


class TSIGKeyPayload(BaseModel):
    id: int
    name: str
    algorithm: str = "hmac-sha256"
    secret: str
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        # The name is a BIND key identifier rendered verbatim as
        # key "<name>" in named.conf.local (also inside zone blocks
        # via render_zone_block's tsig_key_name) — treat it as a domain name.
        return _require_domain_name(value)

    @field_validator("algorithm")
    @classmethod
    def _valid_algorithm(cls, value: str) -> str:
        if value not in TSIG_ALGORITHMS:
            raise ValueError(f"unsupported TSIG algorithm: {value!r}")
        return value

    @field_validator("secret")
    @classmethod
    def _valid_secret(cls, value: str) -> str:
        if not value:
            raise ValueError("TSIG secret must not be empty")
        try:
            base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise ValueError(f"TSIG secret is not valid base64: {value!r}") from exc
        return value


class DNSSECKeyPayload(BaseModel):
    id: int
    key_type: str
    algorithm: str
    key_size: int
    key_tag: int | None = None
    public_key_path: str | None = None
    private_key_path: str | None = None
    public_dnskey: str | None = None
    ds_record: str | None = None
    is_active: bool = True


class DNSRecordPayload(BaseModel):
    name: str
    record_type: str
    content: str
    ttl: int = 3600
    priority: int = 0
    weight: int = 0
    port: int = 0

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        return _require_record_name(value)

    @field_validator("record_type")
    @classmethod
    def _valid_record_type(cls, value: str) -> str:
        if value.upper() not in SUPPORTED_RECORD_TYPES:
            raise ValueError(f"unsupported record type: {value!r}")
        return value

    @model_validator(mode="after")
    def _valid_content(self) -> "DNSRecordPayload":
        # TXT rdata is quoted+escaped by render.py, so it stays free text.
        if self.record_type.upper() == "TXT":
            return self
        if not self.content:
            raise ValueError(f"record content for {self.record_type} must not be empty")
        forbidden = (
            _FORBIDDEN_RDATA_CHARS_CAA
            if self.record_type.upper() == "CAA"
            else _FORBIDDEN_RDATA_CHARS
        )
        bad = [char for char in forbidden if char in self.content]
        if bad:
            raise ValueError(
                f"record content for {self.record_type} contains forbidden "
                f"characters {bad!r}"
            )
        return self


class DNSZonePayload(BaseModel):
    id: int
    name: str
    zone_type: str
    enabled: bool = True
    is_reverse: bool = False
    serial: int
    refresh: int
    retry: int
    expire: int
    minimum_ttl: int
    master_server_address: str | None = None
    transfer_tsig_key_id: int | None = None
    dnssec_enabled: bool = False
    dnssec_algorithm: str = "ECDSAP256SHA256"
    dnssec_ksk_size: int = 256
    dnssec_zsk_size: int = 256
    records: list[DNSRecordPayload] = Field(default_factory=list)
    dnssec_keys: list[DNSSECKeyPayload] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        return _require_domain_name(value)

    @field_validator("zone_type")
    @classmethod
    def _valid_zone_type(cls, value: str) -> str:
        if value not in SUPPORTED_ZONE_TYPES:
            raise ValueError(f"unsupported zone type: {value!r}")
        return value

    @field_validator("master_server_address")
    @classmethod
    def _valid_master_address(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return _require_master_address(value)


class DNSServerConfigPayload(BaseModel):
    server_id: int
    name: str
    listening_addresses: list[str] = Field(
        default_factory=lambda: ["0.0.0.0", "::"]
    )
    port: int = 53
    is_recursive: bool = True
    is_authoritative: bool = True
    forwarders: list[str] = Field(default_factory=list)
    allow_query: list[str] = Field(
        default_factory=lambda: ["0.0.0.0/0", "::/0"]
    )
    allow_transfer: list[str] = Field(
        default_factory=lambda: ["127.0.0.1", "::1"]
    )
    also_notify: list[str] = Field(default_factory=list)
    tsig_keys: list[TSIGKeyPayload] = Field(default_factory=list)
    zones: list[DNSZonePayload] = Field(default_factory=list)

    @field_validator("listening_addresses")
    @classmethod
    def _valid_listening_addresses(cls, value: list[str]) -> list[str]:
        return [_require_listening_address(entry) for entry in value]

    @field_validator("forwarders", "allow_query", "allow_transfer", "also_notify")
    @classmethod
    def _valid_ip_lists(cls, value: list[str]) -> list[str]:
        return [_require_ip_or_cidr(entry) for entry in value]


class ApplyResult(BaseModel):
    success: bool
    message: str
    updated_at: datetime


class SignResult(BaseModel):
    success: bool
    zone_id: int
    zone_name: str
    ksk: DNSSECKeyPayload
    zsk: DNSSECKeyPayload
    updated_at: datetime
