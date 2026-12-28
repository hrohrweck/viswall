import base64
import re
import ipaddress
import logging
from pydantic import BaseModel, Field, IPvAnyNetwork, field_validator, model_validator
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, timedelta, timezone
from enum import Enum


def to_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Normalize a client-supplied datetime to naive UTC.

    Timestamps are stored naive-UTC throughout the database, and asyncpg
    rejects comparisons between timezone-aware arguments and naive
    TIMESTAMP columns ("can't subtract offset-naive and offset-aware
    datetimes"). Clients send ISO strings that Pydantic parses into
    aware datetimes, so everything crossing the validation boundary is
    converted to naive UTC before it reaches a query.
    """
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# WireGuard config-value validation (F2 BLOCKER #3)
# ---------------------------------------------------------------------------

#: WireGuard keys are 32 bytes rendered as 44 base64 chars + trailing "=".
_WG_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")

#: Characters that can break out of a wg-quick config line (newline injection
#: into a root-run config is RCE via PostUp) or alter an assignment.
_WG_FORBIDDEN = ("\n", "\r", "=")


def _reject_wg_forbidden(value: str, label: str) -> str:
    if any(ch in value for ch in _WG_FORBIDDEN):
        raise ValueError(
            f"{label} contains characters that cannot appear in a WireGuard config value"
        )
    return value


def validate_wg_key(value: Optional[str], label: str) -> Optional[str]:
    """A WireGuard key must be 44-char base64 (the trailing '=' is the only one)."""
    if value is None:
        return None
    if not _WG_KEY_RE.fullmatch(value):
        raise ValueError(f"{label} must be a 44-character base64 WireGuard key")
    return value


def validate_wg_cidr_list(value: Optional[str]) -> Optional[str]:
    """allowed_ips must be a comma-separated list of parseable CIDRs."""
    if value is None:
        return None
    tokens = [token.strip() for token in value.split(",") if token.strip()]
    if not tokens:
        raise ValueError("allowed_ips must list at least one CIDR")
    for token in tokens:
        _reject_wg_forbidden(token, "allowed_ips")
        try:
            ipaddress.ip_network(token, strict=False)
        except ValueError as exc:
            raise ValueError(f"invalid CIDR in allowed_ips: {token!r}") from exc
    return value


def validate_wg_local_address(value: Optional[str]) -> Optional[str]:
    """local_address must be a strict IPv4Interface/IPv6Interface (with prefix)."""
    if value is None:
        return None
    _reject_wg_forbidden(value, "local_address")
    try:
        ipaddress.ip_interface(value)
    except ValueError as exc:
        raise ValueError(
            f"local_address must be an IPv4/IPv6 address with prefix: {value!r}"
        ) from exc
    return value


def validate_wg_endpoint(value: Optional[str]) -> Optional[str]:
    """endpoint must be ``host``, ``host:port`` or bracketed ``[v6]:port``."""
    if value is None:
        return None
    _reject_wg_forbidden(value, "endpoint")
    candidate = value.strip()
    if not candidate:
        raise ValueError("endpoint must not be empty")
    if candidate.startswith("["):
        match = re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::(\d+))?", candidate)
        if not match:
            raise ValueError(f"invalid endpoint: {value!r}")
        port = match.group(1)
    else:
        parts = candidate.split(":")
        if len(parts) > 2 or not re.fullmatch(r"[A-Za-z0-9.\-]+", parts[0]):
            raise ValueError(f"invalid endpoint: {value!r}")
        port = parts[1] if len(parts) == 2 else None
    if port is not None:
        try:
            if not 1 <= int(port) <= 65535:
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"invalid endpoint port: {value!r}") from exc
    return value


def validate_nat_to_addr(value: Optional[str]) -> Optional[str]:
    """NAT to_source/to_destination: ``<ip>(:<port>)?`` (v4) or ``[<v6>](:<port>)?``.

    F2 MAJOR #4 — these values are rendered verbatim into the agent's
    ruleset, so newline/CR/`=` (nft statement injection) and anything that is
    not a strict address[:port] form is rejected here at the schema boundary.
    """
    if value is None:
        return None
    # A blank target means "not set" (the UI sends "" for an unused target).
    if value.strip() == "":
        return None
    if any(ch in value for ch in ("\n", "\r", "=")):
        raise ValueError("NAT target contains characters that cannot appear in a ruleset value")
    if value.startswith("["):
        match = re.fullmatch(r"\[([0-9a-fA-F:.%]+)\](?::(\d{1,5}))?", value)
        if not match:
            raise ValueError(f"invalid NAT target: {value!r}")
        try:
            address = str(ipaddress.IPv6Address(match.group(1)))
        except ValueError as exc:
            raise ValueError(f"invalid NAT target: {value!r}") from exc
        port_text = match.group(2)
        if port_text is not None and not 1 <= int(port_text) <= 65535:
            raise ValueError(f"invalid NAT target port: {value!r}")
        return f"[{address}]" + (f":{port_text}" if port_text else "")
    if ":" in value:
        address_text, _, port_text = value.rpartition(":")
        if not re.fullmatch(r"\d{1,5}", port_text):
            raise ValueError(f"invalid NAT target: {value!r}")
        if not 1 <= int(port_text) <= 65535:
            raise ValueError(f"invalid NAT target port: {value!r}")
        try:
            address = str(ipaddress.IPv4Address(address_text))
        except ValueError as exc:
            raise ValueError(f"invalid NAT target: {value!r}") from exc
        return f"{address}:{port_text}"
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError as exc:
        raise ValueError(f"invalid NAT target: {value!r}") from exc


# Enums
class AuthBackend(str, Enum):
    LOCAL = "local"
    LDAP = "ldap"
    ACTIVE_DIRECTORY = "ad"


class UserRole(str, Enum):
    SUPERADMIN = "superadmin"
    ADMIN = "admin"
    USER = "user"
    READONLY = "readonly"


class InstanceStatus(str, Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    ERROR = "error"
    MAINTENANCE = "maintenance"


logger = logging.getLogger(__name__)

AGENT_STATUS_SYNONYMS = {"ok": InstanceStatus.ACTIVE}
_warned_status_words: set[str] = set()


def normalize_agent_status(raw) -> InstanceStatus:
    """Map an agent heartbeat status word onto InstanceStatus.

    Agents post {"status": "ok"} (firewall/vpn) or omit the key (dns/node);
    the gateway owns the vocabulary, so unknown words map to ERROR (loud),
    never silently ACTIVE. Add a synonym only when a sender ships it.
    """
    if not raw:
        return InstanceStatus.ACTIVE
    if isinstance(raw, str) and raw in AGENT_STATUS_SYNONYMS:
        return AGENT_STATUS_SYNONYMS[raw]
    if isinstance(raw, str):
        try:
            return InstanceStatus(raw)
        except ValueError:
            pass
    # Once per value: the 30s heartbeat cadence must not spam the log.
    # repr() keeps the key hashable when raw is a dict/list payload.
    key = repr(raw)
    if key not in _warned_status_words:
        _warned_status_words.add(key)
        logger.warning("unknown agent heartbeat status %r stored as error", raw)
    return InstanceStatus.ERROR


class FirewallAction(str, Enum):
    ACCEPT = "accept"
    DROP = "drop"
    REJECT = "reject"


# Instance Schemas
class InstanceBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    hostname: str = Field(..., min_length=1, max_length=255)
    capabilities: List[str] = Field(default_factory=list)


class InstanceCreate(InstanceBase):
    api_key: Optional[str] = None  # Generated if not provided


class InstanceUpdate(BaseModel):
    name: Optional[str] = None
    hostname: Optional[str] = None
    status: Optional[InstanceStatus] = None
    capabilities: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None


class InstanceResponse(InstanceBase):
    id: int
    api_endpoint: str
    status: InstanceStatus
    last_seen: Optional[datetime]
    config: Dict[str, Any]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class InstanceApiKeyResponse(BaseModel):
    """Admin-only reveal of the instance API key, needed for agent enrollment."""

    instance_id: int
    api_key: str


# User Schemas
class UserBase(BaseModel):
    username: str = Field(..., min_length=3, max_length=100)
    email: str = Field(..., max_length=255)
    auth_backend: AuthBackend = AuthBackend.LOCAL
    role: UserRole = UserRole.USER


class UserCreate(UserBase):
    password: Optional[str] = Field(None, min_length=8)
    instances: List[int] = Field(default_factory=list)


class UserUpdate(BaseModel):
    email: Optional[str] = None
    role: Optional[UserRole] = None
    is_active: Optional[bool] = None
    instances: Optional[List[int]] = None
    preferences: Optional[Dict[str, Any]] = None

    @field_validator("email", "role", "is_active", "instances", "preferences")
    @classmethod
    def reject_explicit_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("Field may not be null")
        return value


class UserResponse(UserBase):
    id: int
    is_active: bool
    instances: List[int]
    preferences: Dict[str, Any]
    last_login: Optional[datetime]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class UserPasswordChange(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=8)


# Auth Schemas
class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class LDAPConfig(BaseModel):
    server_url: str
    bind_dn: str
    bind_password: str
    base_dn: str
    user_filter: str = "(objectClass=person)"
    group_filter: Optional[str] = None


# Firewall Rule Schemas
class FirewallRuleBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    enabled: bool = True
    source_type: str = "any"
    source_value: Optional[str] = None
    dest_type: str = "any"
    dest_value: Optional[str] = None
    service_protocol: str = "tcp"
    service_ports: Optional[str] = None
    action: FirewallAction = FirewallAction.ACCEPT
    log_enabled: bool = False
    limit: Optional[str] = None


class FirewallRuleCreate(FirewallRuleBase):
    pass


class FirewallRuleUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    enabled: Optional[bool] = None
    source_type: Optional[str] = None
    source_value: Optional[str] = None
    dest_type: Optional[str] = None
    dest_value: Optional[str] = None
    service_protocol: Optional[str] = None
    service_ports: Optional[str] = None
    action: Optional[FirewallAction] = None
    log_enabled: Optional[bool] = None
    limit: Optional[str] = None


class FirewallRuleResponse(FirewallRuleBase):
    id: int
    instance_id: int
    order_index: int
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# NAT Rule Schemas
class NATRuleBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    enabled: bool = True
    type: str = "snat"  # snat, dnat, masquerade
    interface: Optional[str] = None
    source_network: Optional[str] = None
    dest_network: Optional[str] = None
    to_source: Optional[str] = None
    to_destination: Optional[str] = None
    service_protocol: Optional[str] = None
    service_ports: Optional[str] = None

    # F2 MAJOR #4: NAT targets are rendered verbatim into the agent's
    # ruleset — a newline injects arbitrary nft statements (e.g.
    # ``flush chain input``) into a root-run ``nft -f``. Only
    # ``<ip>(:<port>)?`` (v4) / ``[<v6>](:<port>)?`` forms may pass.
    @field_validator("to_source", "to_destination")
    @classmethod
    def _v_to_addr(cls, value: Optional[str]) -> Optional[str]:
        return validate_nat_to_addr(value)

class NATRuleCreate(NATRuleBase):
    pass

class NATRuleResponse(NATRuleBase):
    id: int
    instance_id: int
    order_index: int
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class InterfaceRoute(BaseModel):
    """Static route attached to a managed interface (relayed to the node agent)."""

    to: str  # destination CIDR, e.g. "10.80.0.0/16"
    via: Optional[str] = None  # next-hop gateway; None for on-link routes
    on_link: bool = False


class NetworkInterfaceBase(BaseModel):
    name: str = Field(..., max_length=50)
    type: str = "other"
    config_type: str = "dhcp"
    ip_address: Optional[str] = None
    netmask: Optional[str] = None
    gateway: Optional[str] = None
    mtu: Optional[int] = Field(default=None, ge=68, le=65535)
    ipv6_address: Optional[str] = None
    ipv6_gateway: Optional[str] = None
    dns_servers: Optional[List[str]] = None
    routes: Optional[List[InterfaceRoute]] = None
    bandwidth_in: Optional[int] = None  # kbps
    bandwidth_out: Optional[int] = None
    description: Optional[str] = Field(default=None, max_length=255)
    enabled: bool = True


class NetworkInterfaceCreate(NetworkInterfaceBase):
    pass


class NetworkInterfaceUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=50)
    type: Optional[str] = None
    config_type: Optional[str] = None
    ip_address: Optional[str] = None
    netmask: Optional[str] = None
    gateway: Optional[str] = None
    mtu: Optional[int] = Field(default=None, ge=68, le=65535)
    ipv6_address: Optional[str] = None
    ipv6_gateway: Optional[str] = None
    dns_servers: Optional[List[str]] = None
    routes: Optional[List[InterfaceRoute]] = None
    bandwidth_in: Optional[int] = None
    bandwidth_out: Optional[int] = None
    description: Optional[str] = Field(default=None, max_length=255)
    enabled: Optional[bool] = None


class NetworkInterfaceResponse(NetworkInterfaceBase):
    id: int
    instance_id: int
    updated_at: datetime

    class Config:
        from_attributes = True


# Host interface live-state / apply (relayed from the node agent)
class InterfaceLiveAddress(BaseModel):
    address: str
    prefixlen: int


class InterfaceLiveState(BaseModel):
    name: str
    operstate: str = "unknown"
    up: bool = False
    mtu: Optional[int] = None
    mac: Optional[str] = None
    addresses: List[InterfaceLiveAddress] = Field(default_factory=list)
    has_default_route: bool = False


class InterfaceLiveStateResponse(BaseModel):
    interfaces: List[InterfaceLiveState] = Field(default_factory=list)
    default_route_interface: Optional[str] = None
    default_gateway: Optional[str] = None


class InterfaceApplyRequest(BaseModel):
    force: bool = False


class InterfaceApplyChange(BaseModel):
    interface: str
    action: str
    detail: str
    ok: bool = True


class InterfaceApplyResultResponse(BaseModel):
    success: bool
    changes: List[InterfaceApplyChange] = Field(default_factory=list)
    default_route_interface: Optional[str] = None
    netplan_file: Optional[str] = None
    netplan_written: bool = False
    message: str = ""


# Mail Domain Schemas
_MTA_HOST_PATTERN = re.compile(
    r"^"
    r"(?:"
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\."
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\."
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\."
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
    r"|\[[0-9A-Fa-f:.]+\]"
    r"|[0-9A-Fa-f]*:[0-9A-Fa-f:]*[0-9A-Fa-f]+"
    r"|[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
    r")"
    r"$"
)


def validate_mta_forward_host(value: Optional[str]) -> Optional[str]:
    """MTA forward host must be an IPv4 address, bracketed-or-bare IPv6, or a
    hostname: no scheme, no path, no whitespace."""
    if value is None:
        return None
    stripped = value.strip()
    if stripped != value:
        raise ValueError("mta_forward_host must not have leading or trailing whitespace")
    if not stripped:
        raise ValueError("mta_forward_host must not be empty")
    if not _MTA_HOST_PATTERN.fullmatch(stripped):
        raise ValueError(
            "mta_forward_host must be an IPv4 address, IPv6 address, or hostname "
            "without scheme, path, or whitespace"
        )
    return stripped


class MailDomainBase(BaseModel):
    domain: str = Field(..., max_length=255)
    enabled: bool = True
    spam_filter_enabled: bool = True
    virus_scan_enabled: bool = True
    dkim_enabled: bool = True
    dmarc_enabled: bool = True
    spf_enabled: bool = True
    llm_enabled: bool = False
    groupware_enabled: bool = False
    mta_forward_enabled: bool = False
    mta_forward_host: Optional[str] = None
    mta_forward_port: int = Field(default=25, ge=1, le=65535)

    @field_validator("mta_forward_host")
    @classmethod
    def _validate_mta_forward_host(cls, value: Optional[str]) -> Optional[str]:
        return validate_mta_forward_host(value)


class MailDomainCreate(MailDomainBase):
    llm_config: Optional[Dict[str, Any]] = None

    @model_validator(mode="after")
    def _mta_forward_host_required_when_enabled(self) -> "MailDomainCreate":
        if self.mta_forward_enabled and not self.mta_forward_host:
            raise ValueError("mta_forward_host is required when MTA forwarding is enabled")
        return self


class MailDomainUpdate(BaseModel):
    enabled: Optional[bool] = None
    spam_filter_enabled: Optional[bool] = None
    virus_scan_enabled: Optional[bool] = None
    dkim_enabled: Optional[bool] = None
    dmarc_enabled: Optional[bool] = None
    spf_enabled: Optional[bool] = None
    llm_enabled: Optional[bool] = None
    groupware_enabled: Optional[bool] = None
    llm_config: Optional[Dict[str, Any]] = None
    mta_forward_enabled: Optional[bool] = None
    mta_forward_host: Optional[str] = None
    mta_forward_port: Optional[int] = Field(None, ge=1, le=65535)

    @field_validator("mta_forward_host")
    @classmethod
    def _validate_mta_forward_host(cls, value: Optional[str]) -> Optional[str]:
        return validate_mta_forward_host(value)


class MailDomainResponse(MailDomainBase):
    id: int
    instance_id: int
    llm_config: Dict[str, Any]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class MailDnsRecordSpec(BaseModel):
    key: str
    type: str
    name: str
    value: Optional[str] = None
    note: Optional[str] = None


class MailDnsRecordsResponse(BaseModel):
    domain: str
    records: List[MailDnsRecordSpec]


MailDnsCheckStatus = Literal["correct", "incorrect", "missing", "error"]


class MailDnsCheckItem(BaseModel):
    key: str
    type: str
    name: str
    expected_value: Optional[str] = None
    found_values: List[str] = Field(default_factory=list)
    status: MailDnsCheckStatus
    detail: Optional[str] = None


class MailDnsCheckResponse(BaseModel):
    checked_at: datetime
    results: List[MailDnsCheckItem]


# Mail User Schemas
class MailUserBase(BaseModel):
    username: str = Field(..., max_length=100)
    full_name: Optional[str] = None
    quota_bytes: int = 1073741824
    enabled: bool = True


class MailUserCreate(MailUserBase):
    password: Optional[str] = None
    forward_to: List[str] = Field(default_factory=list)

    # Mirror of the MailboxForm rule: reject browser-autofilled full
    # addresses (e.g. "alice@test.example") at the API boundary.
    @field_validator("username")
    @classmethod
    def _v_username_local_part(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._+-]{0,62}[A-Za-z0-9])?", value):
            raise ValueError(
                "Mailbox username must be the local part only: letters, digits, '.', '_', '+', '-'; "
                "it must start and end with a letter or digit"
            )
        return value


class MailUserUpdate(BaseModel):
    full_name: Optional[str] = None
    password: Optional[str] = None
    quota_bytes: Optional[int] = None
    enabled: Optional[bool] = None
    forward_to: Optional[List[str]] = None
    vacation_enabled: Optional[bool] = None
    vacation_message: Optional[str] = None


class MailUserResponse(MailUserBase):
    id: int
    domain_id: int
    quota_used: int
    forward_to: List[str]
    vacation_enabled: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# Mail Alias Schemas
_ALIAS_SOURCE_PATTERN = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_ALIAS_DESTINATION_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_source(value: str) -> str:
    """Alias source is '*' (catch-all) or a local-part: no '@', no whitespace."""
    if value != "*" and not _ALIAS_SOURCE_PATTERN.fullmatch(value):
        raise ValueError("Invalid alias source: must be '*' or a local-part without '@' or whitespace")
    return value


def validate_destination(value: str) -> str:
    """Alias destination must be a valid email address."""
    if not _ALIAS_DESTINATION_PATTERN.fullmatch(value):
        raise ValueError("Invalid alias destination: must be a valid email address")
    return value


class MailAliasBase(BaseModel):
    source: str = Field(..., max_length=255)
    destination: str = Field(..., max_length=255)
    enabled: bool = True

    @field_validator("source")
    @classmethod
    def _validate_source(cls, value: str) -> str:
        return validate_source(value)

    @field_validator("destination")
    @classmethod
    def _validate_destination(cls, value: str) -> str:
        return validate_destination(value)


class MailAliasCreate(MailAliasBase):
    pass


class MailAliasUpdate(MailAliasBase):
    source: Optional[str] = Field(None, max_length=255)
    destination: Optional[str] = Field(None, max_length=255)
    enabled: Optional[bool] = None


class MailAliasResponse(MailAliasBase):
    id: int
    domain_id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# Category Config Schema
class CategoryConfig(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)
    color: str = Field(..., max_length=20)
    default_action: str = Field(default="deliver", max_length=20)


# Mail Message Schemas
class MailMessageBase(BaseModel):
    sender: str = Field(..., max_length=255)
    recipients: List[str] = Field(default_factory=list)
    subject: Optional[str] = Field(None, max_length=500)
    size_bytes: Optional[int] = None
    body_preview: Optional[str] = None


class MailMessageCreate(MailMessageBase):
    message_id: str = Field(..., max_length=255)
    domain_id: int


class MailMessageResponse(MailMessageBase):
    id: int
    domain_id: int
    message_id: str
    spam_score: Optional[float] = None
    virus_status: Optional[str] = None
    llm_category: Optional[str] = None
    llm_confidence: Optional[float] = None
    llm_reason: Optional[str] = None
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    classified_at: Optional[datetime] = None
    action_taken: str = "pending"
    action_reason: Optional[str] = None
    action_taken_at: Optional[datetime] = None
    action_taken_by: Optional[int] = None
    status: str = "pending"
    received_at: datetime

    class Config:
        from_attributes = True


class MailClassificationResult(BaseModel):
    category: str
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason: str


class MailMessageListParams(BaseModel):
    category: Optional[str] = None
    status: Optional[str] = None
    date_from: Optional[datetime] = None
    date_to: Optional[datetime] = None
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class MailMessageActionRequest(BaseModel):
    action: str = Field(..., max_length=20)
    reason: Optional[str] = None


class MailLogsPage(BaseModel):
    """One page of exim mainlog lines from a mail agent.
    next_offset None = end of data. since/until are agent-local time
    ("YYYY-MM-DD HH:MM[:SS]"). Offsets are per-request; rotation between
    requests may shift them (tolerated drift)."""
    lines: List[str]
    total_matched: int
    next_offset: Optional[int] = None


# Metrics Schemas
class MetricSnapshotBase(BaseModel):
    cpu_percent: Optional[float] = None
    memory_percent: Optional[float] = None
    memory_used_bytes: Optional[int] = None
    memory_total_bytes: Optional[int] = None
    disk_percent: Optional[float] = None
    disk_used_bytes: Optional[int] = None
    disk_total_bytes: Optional[int] = None
    interface_stats: Optional[List[Dict[str, Any]]] = None
    mail_queue_size: Optional[int] = None
    mail_inbound_count: Optional[int] = None
    mail_outbound_count: Optional[int] = None
    mail_spam_count: Optional[int] = None
    mail_virus_count: Optional[int] = None


class MetricSnapshotCreate(MetricSnapshotBase):
    timestamp: Optional[datetime] = None


class MetricSnapshotResponse(MetricSnapshotBase):
    id: int
    instance_id: int
    timestamp: datetime

    class Config:
        from_attributes = True


class MetricsQuery(BaseModel):
    instance_ids: Optional[List[int]] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    granularity: str = "5m"  # 1m, 5m, 1h, 1d

    _naive_utc = field_validator("start_time", "end_time")(to_naive_utc)

    @model_validator(mode="after")
    def _cap_query_window(self):
        # Resource guard: unbounded start times scanned the whole metric_snapshots table.
        now = datetime.utcnow()  # single read: two reads measure 30d + microseconds on the default path
        if self.start_time is None:
            self.start_time = now - timedelta(days=30)
        if (self.end_time or now) - self.start_time > timedelta(days=30):
            raise ValueError("Query window must not exceed 30 days")
        return self


class MetricsSummary(BaseModel):
    instance_id: int
    cpu_avg: float
    cpu_max: float
    memory_avg: float
    memory_max: float
    disk_avg: float
    disk_max: float
    network_in_total: int
    network_out_total: int
    mail_total_inbound: int
    mail_total_outbound: int
    period_start: datetime
    period_end: datetime


# Routing Rule Schemas
class RoutingRuleBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    enabled: bool = True
    source_network: Optional[str] = None
    dest_network: Optional[str] = None
    service: Optional[str] = None
    inbound_interface: Optional[str] = None
    gateway: Optional[str] = None
    outbound_interface: Optional[str] = None
    mark: Optional[int] = None
    order_index: Optional[int] = None


class RoutingRuleCreate(RoutingRuleBase):
    pass


class RoutingRuleUpdate(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None
    source_network: Optional[str] = None
    dest_network: Optional[str] = None
    service: Optional[str] = None
    inbound_interface: Optional[str] = None
    gateway: Optional[str] = None
    outbound_interface: Optional[str] = None
    mark: Optional[int] = None
    order_index: Optional[int] = None


class RoutingRuleResponse(RoutingRuleBase):
    id: int
    instance_id: int
    order_index: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# Audit Log Schemas
class AuditLogResponse(BaseModel):
    id: int
    user_id: Optional[int]
    instance_id: Optional[int]
    action: str
    resource_type: str
    resource_id: Optional[str]
    old_value: Optional[Dict[str, Any]]
    new_value: Optional[Dict[str, Any]]
    ip_address: Optional[str]
    timestamp: datetime

    class Config:
        from_attributes = True


# LLM Configuration Schema
class LLMConfig(BaseModel):
    provider: str = "openai"  # openai, anthropic, local
    model: str = "gpt-4"
    api_key: Optional[str] = None
    api_base: Optional[str] = None
    temperature: float = 0.3
    max_tokens: int = 500
    system_prompt: str = "You are an email classification assistant."

    # Classification settings
    auto_classify: bool = False
    confidence_threshold: float = 0.8
    categories: List[str] = Field(
        default_factory=lambda: [
            "important",
            "newsletter",
            "social",
            "promotional",
            "spam",
            "work",
        ]
    )


# ============================================================================
# LLM PROVIDER REGISTRY SCHEMAS
# ============================================================================


class LLMProviderType(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OLLAMA = "ollama"
    CUSTOM = "custom"


class LLMProviderBase(BaseModel):
    name: str
    provider_type: LLMProviderType
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    is_enabled: bool = True
    is_default: bool = False


class LLMProviderCreate(LLMProviderBase):
    pass


class LLMProviderUpdate(BaseModel):
    name: Optional[str] = None
    provider_type: Optional[LLMProviderType] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    is_enabled: Optional[bool] = None
    is_default: Optional[bool] = None


class LLMProviderResponse(LLMProviderBase):
    id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class LLMModelBase(BaseModel):
    name: str
    display_name: Optional[str] = None
    description: Optional[str] = None
    max_tokens: Optional[int] = None
    supports_vision: bool = False
    is_enabled: bool = True


class LLMModelCreate(LLMModelBase):
    provider_id: int


class LLMModelUpdate(BaseModel):
    name: Optional[str] = None
    display_name: Optional[str] = None
    description: Optional[str] = None
    max_tokens: Optional[int] = None
    supports_vision: Optional[bool] = None
    is_enabled: Optional[bool] = None


class LLMModelResponse(LLMModelBase):
    id: int
    provider_id: int
    created_at: datetime

    class Config:
        from_attributes = True


class LLMProviderTestRequest(BaseModel):
    """Optional body for the provider test-connection endpoint."""
    model: Optional[str] = None


class LLMModelDiscovery(BaseModel):
    """A model advertised by a live provider (not necessarily stored in the DB)."""
    id: str
    display_name: Optional[str] = None
    size: Optional[int] = None
    owned_by: Optional[str] = None


class LLMModelDiscoveryResponse(BaseModel):
    provider_id: int
    provider_type: str
    models: List[LLMModelDiscovery]


class LLMModelSyncResponse(BaseModel):
    provider_id: int
    discovered: int
    created: int


class LLMUseCase(str, Enum):
    EMAIL_CLASSIFICATION = "email_classification"
    ASSISTANT_CHAT = "assistant_chat"
    SECURITY_AUDIT = "security_audit"


class LLMUseCaseConfigBase(BaseModel):
    use_case: LLMUseCase
    provider_id: Optional[int] = None
    model_id: Optional[int] = None
    temperature: float = 0.3
    max_tokens: int = 500
    top_p: float = 1.0
    system_prompt: Optional[str] = None
    timeout_seconds: int = 30
    is_enabled: bool = True


class LLMUseCaseConfigCreate(LLMUseCaseConfigBase):
    pass


class LLMUseCaseConfigUpdate(BaseModel):
    use_case: Optional[LLMUseCase] = None
    provider_id: Optional[int] = None
    model_id: Optional[int] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    top_p: Optional[float] = None
    system_prompt: Optional[str] = None
    timeout_seconds: Optional[int] = None
    is_enabled: Optional[bool] = None


class LLMUseCaseConfigResponse(LLMUseCaseConfigBase):
    id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ============================================================================
# VPN SCHEMAS - Multi-Protocol Support
# ============================================================================


class VPNProtocol(str, Enum):
    WIREGUARD = "wireguard"
    IPSEC = "ipsec"
    OPENVPN = "openvpn"
    PPTP = "pptp"
    L2TP = "l2tp"


class VPNStatus(str, Enum):
    RUNNING = "running"
    STOPPED = "stopped"
    ERROR = "error"
    RESTARTING = "restarting"


class VPNClientType(str, Enum):
    USER = "user"  # Road warrior
    SITE = "site"  # Site-to-site
    SERVICE = "service"  # Service account


class VPNAuthType(str, Enum):
    CERT = "cert"
    PASSWORD = "password"
    SSO = "sso"
    PSK = "psk"
    PUBLIC_KEY = "public_key"


# WireGuard Specific
class WireGuardConfig(BaseModel):
    private_key: Optional[str] = None
    public_key: Optional[str] = None
    listen_port: int = Field(default=51820, ge=1, le=65535)
    network_cidr: str = "10.200.0.0/24"
    ipv6_tunnel_network: Optional[str] = None
    ipv6_nat_enabled: bool = False
    post_up: Optional[str] = None
    post_down: Optional[str] = None

    # Performance tuning
    mtu: int = 1420


class WireGuardPeerConfig(BaseModel):
    public_key: str
    preshared_key: Optional[str] = None
    allowed_ips: str = "0.0.0.0/0, ::/0"
    persistent_keepalive: int = Field(default=25, ge=0, le=65535)
    endpoint: Optional[str] = None  # For site-to-site


# IPsec Specific
class IPSecConfig(BaseModel):
    tunnel_type: str = "ikev2"  # ikev2 (recommended), ikev1

    # Phase 1 (IKE) - Modern defaults
    ike_encryption: str = "aes256gcm16"
    ike_integrity: str = "sha384"
    ike_dh_group: str = "ecp384"  # Elliptic curve
    ike_lifetime: int = 86400

    # Phase 2 (ESP)
    esp_encryption: str = "aes256gcm16"
    esp_integrity: str = "sha384"
    esp_dh_group: Optional[str] = "ecp384"  # PFS
    esp_lifetime: int = 3600

    # Authentication
    auth_method: str = "pubkey"  # pubkey, psk, eap-mschapv2, eap-tls

    # Dead Peer Detection
    dpd_enabled: bool = True
    dpd_interval: int = 30
    dpd_timeout: int = 120

    # Mobile config
    mobike: bool = True  # IKEv2 Mobility and Multihoming


# OpenVPN Specific
class OpenVPNConfig(BaseModel):
    mode: str = "tun"  # tun (routed), tap (bridged)
    topology: str = "subnet"

    # Crypto - Modern secure defaults
    cipher: str = "AES-256-GCM"
    auth_digest: str = "SHA256"
    tls_version_min: str = "1.2"
    tls_cipher: str = (
        "TLS-ECDHE-ECDSA-WITH-AES-256-GCM-SHA384:TLS-ECDHE-RSA-WITH-AES-256-GCM-SHA384"
    )

    # Connection
    protocol: str = "udp"  # udp (recommended), tcp
    port: int = 1194

    # Performance
    compression: Optional[str] = None  # None recommended (VORACLE attack)
    fast_io: bool = True

    # Features
    duplicate_cn: bool = False
    client_to_client: bool = False
    max_clients: int = 1024

    # Keepalive
    keepalive_interval: int = 10
    keepalive_timeout: int = 120


# L2TP/IPsec Specific (Legacy)
class L2TPConfig(BaseModel):
    ppp_interface: str = "ppp0"
    ppp_options: List[str] = Field(
        default_factory=lambda: [
            "noaccomp",
            "nopcomp",
            "nocrtscts",
            "idle 1800",
            "mtu 1280",
            "mru 1280",
        ]
    )
    ipsec_psk: Optional[str] = None
    chap_secrets: bool = True
    ms_dns: List[str] = Field(default_factory=lambda: ["8.8.8.8", "8.8.4.4"])


# PPTP Specific (Legacy - not recommended)
class PPTPConfig(BaseModel):
    ppp_interface: str = "ppp0"
    require_mppe: bool = True  # MPPE encryption (still weak)
    ms_dns: List[str] = Field(default_factory=lambda: ["8.8.8.8"])


# Main VPN Server Schemas
class VPNServerBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    enabled: bool = True
    protocol: VPNProtocol

    # Network
    listen_address: str = "0.0.0.0"
    listen_port: Optional[int] = None
    network_cidr: str = "10.200.0.0/24"
    ipv6_tunnel_network: Optional[str] = None

    # Client settings
    dns_servers: List[str] = Field(default_factory=lambda: ["1.1.1.1", "1.0.0.1"])
    push_routes: List[str] = Field(default_factory=list)
    internet_redirect: bool = False

    # Outgoing tunnel (WireGuard client / site-to-site mode).
    tunnel_type: Optional[Literal["server", "client", "site-to-site"]] = "server"
    endpoint: Optional[str] = None  # remote endpoint, e.g. base0.example:51820
    peer_public_key: Optional[str] = None  # remote peer's WireGuard public key
    allowed_ips: Optional[str] = None  # e.g. "10.80.0.0/16"
    persistent_keepalive: Optional[int] = Field(default=25, ge=0, le=65535)
    local_address: Optional[str] = None  # local tunnel address, e.g. 10.80.0.2/32
    # private_key is deliberately NOT on the base: the base is inherited by
    # VPNServerResponse, which answers the require_auth routes list_servers /
    # get_server — a key on the base meant any authenticated user could read
    # the site-to-site tunnel private key (F2 REMAINING MAJOR). The key lives
    # on VPNServerCreate / VPNServerUpdate (write path) and
    # VPNServerAdminResponse (admin read path) only.


class VPNServerCreate(VPNServerBase):
    # Protocol-specific configs
    wireguard_config: Optional[WireGuardConfig] = None
    ipsec_config: Optional[IPSecConfig] = None
    openvpn_config: Optional[OpenVPNConfig] = None
    l2tp_config: Optional[L2TPConfig] = None
    pptp_config: Optional[PPTPConfig] = None

    # SECURITY POSTURE: private_key is stored ONLY for client / site-to-site
    # tunnels and is plaintext at rest in Postgres — the same posture as
    # Instance.api_key today. NEVER commit real key material to the repo
    # (use a clearly fake value in test fixtures; see .gitleaksignore).
    private_key: Optional[str] = None

    # F2 BLOCKER #3: every value that can land in a wg-quick client.conf is
    # validated at the schema boundary (shared by the VPN agent's own
    # render-seam validation). Newline/CR/`=` injection (PostUp RCE), bad
    # CIDRs, bad addresses/endpoints and malformed keys are rejected.
    @field_validator("allowed_ips")
    @classmethod
    def _v_allowed_ips(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_cidr_list(value)

    @field_validator("local_address")
    @classmethod
    def _v_local_address(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_local_address(value)

    @field_validator("endpoint")
    @classmethod
    def _v_endpoint(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_endpoint(value)

    @field_validator("peer_public_key")
    @classmethod
    def _v_peer_public_key(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_key(value, "peer_public_key")

    @field_validator("private_key")
    @classmethod
    def _v_private_key(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_key(value, "private_key")


class VPNServerUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    enabled: Optional[bool] = None
    listen_address: Optional[str] = None
    listen_port: Optional[int] = None
    network_cidr: Optional[str] = None
    dns_servers: Optional[List[str]] = None
    push_routes: Optional[List[str]] = None
    internet_redirect: Optional[bool] = None
    config: Optional[Dict[str, Any]] = None

    # Outgoing tunnel fields (client / site-to-site mode)
    tunnel_type: Optional[Literal["server", "client", "site-to-site"]] = None
    endpoint: Optional[str] = None
    peer_public_key: Optional[str] = None
    allowed_ips: Optional[str] = None
    persistent_keepalive: Optional[int] = Field(default=None, ge=0, le=65535)
    local_address: Optional[str] = None
    private_key: Optional[str] = None

    # Same WireGuard injection guard as VPNServerCreate (F2 BLOCKER #3).
    @field_validator("allowed_ips")
    @classmethod
    def _v_allowed_ips(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_cidr_list(value)

    @field_validator("local_address")
    @classmethod
    def _v_local_address(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_local_address(value)

    @field_validator("endpoint")
    @classmethod
    def _v_endpoint(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_endpoint(value)

    @field_validator("peer_public_key")
    @classmethod
    def _v_peer_public_key(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_key(value, "peer_public_key")

    @field_validator("private_key")
    @classmethod
    def _v_private_key(cls, value: Optional[str]) -> Optional[str]:
        return validate_wg_key(value, "private_key")


class VPNServerResponse(VPNServerBase):
    id: int
    instance_id: int
    status: VPNStatus
    started_at: Optional[datetime] = None
    config: Dict[str, Any]
    connected_clients: int
    bytes_received: int
    bytes_sent: int
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime

    # No private_key field: this is the shape the require_auth routes
    # (list_servers / get_server) return, and it must never carry the
    # site-to-site tunnel private key (F2 REMAINING MAJOR — the base used to
    # provide private_key, so any logged-in user could read it).

    class Config:
        from_attributes = True


class VPNServerAdminResponse(VPNServerResponse):
    """Admin-only server shape: carries the site-to-site tunnel private key.

    Mirrors VPNClientAdminResponse (F2 MAJOR #6): admin-gated routes
    (create / update) answer this variant; the plain VPNServerResponse has no
    private_key, so a non-admin list/detail can never expose the tunnel key.
    """

    private_key: Optional[str] = None


class VPNServerStats(BaseModel):
    server_id: int
    status: VPNStatus
    uptime_seconds: int
    connected_clients: int
    total_bytes_received: int
    total_bytes_sent: int
    client_list: List[Dict[str, Any]]


# VPN Client Schemas
class VPNClientBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    enabled: bool = True
    client_type: VPNClientType = VPNClientType.USER
    auth_type: VPNAuthType = VPNAuthType.CERT

    # Network
    assigned_ip: Optional[str] = None
    allowed_ips: List[str] = Field(default_factory=list)

    # Access override
    push_routes_override: List[str] = Field(default_factory=list)


class VPNClientCreate(VPNClientBase):
    user_id: Optional[int] = None  # Associate with system user
    generate_qr: bool = True  # Generate QR code for mobile


class VPNClientUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    enabled: Optional[bool] = None
    assigned_ip: Optional[str] = None
    allowed_ips: Optional[List[str]] = None
    push_routes_override: Optional[List[str]] = None


class VPNClientResponse(VPNClientBase):
    id: int
    server_id: int
    user_id: Optional[int]

    # Connection tracking
    last_connected: Optional[datetime]
    last_ip: Optional[str]
    connection_count: int
    bytes_received: int
    bytes_sent: int

    # For WireGuard
    public_key: Optional[str]

    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class VPNClientAdminResponse(VPNClientResponse):
    """Admin-only client shape: carries the generated config (which embeds the
    raw WireGuard private key). Non-admin routes answer VPNClientResponse,
    which has no config fields — the key is never listable by a plain user."""

    config_qr: Optional[str]
    config_file: Optional[str]


class VPNClientConfig(BaseModel):
    """Client configuration file for download"""

    client_id: int
    server_name: str
    protocol: VPNProtocol
    config_format: str  # wg-quick, ovpn, mobileconfig, etc.
    config_data: str  # Base64 encoded
    filename: str


# VPN Connection Tracking
class VPNConnectionResponse(BaseModel):
    id: int
    server_id: int
    client_id: int
    client_name: str
    protocol: VPNProtocol
    client_ip: str
    virtual_ip: str
    connected_at: datetime
    bytes_received: int
    bytes_sent: int
    status: str

    class Config:
        from_attributes = True


# VPN Routing
class VPNRouteBase(BaseModel):
    destination: IPvAnyNetwork
    gateway: Optional[str] = None
    metric: int = 0
    apply_to_all: bool = True
    specific_clients: List[int] = Field(default_factory=list)
    description: Optional[str] = None


class VPNRouteCreate(VPNRouteBase):
    pass


class VPNRouteResponse(VPNRouteBase):
    id: int
    server_id: int
    order_index: int
    created_at: datetime

    class Config:
        from_attributes = True


# Bulk operations
class VPNBulkGenerateRequest(BaseModel):
    server_id: int
    count: int = Field(..., ge=1, le=100)
    name_prefix: str = "client"
    auth_type: VPNAuthType = VPNAuthType.PUBLIC_KEY
    generate_qr: bool = True


class VPNBulkGenerateResponse(BaseModel):
    generated: int
    clients: List[VPNClientResponse]
    configs_zip: str  # Base64 encoded zip file


# Recommended protocols helper
class VPNProtocolRecommendation(BaseModel):
    protocol: VPNProtocol
    priority: int  # 1 = highest recommendation
    security_score: int  # 0-100
    performance_score: int  # 0-100
    compatibility_score: int  # 0-100
    description: str
    use_cases: List[str]


# ============================================================================
# TRAFFIC SHAPING / QoS SCHEMAS
# ============================================================================


class QoSAlgorithm(str, Enum):
    CAKE = "cake"
    FQ_CODEL = "fq_codel"
    HTB = "htb"


# --- QoS Traffic Class (used inside HTB policies) ---


class QoSClassBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)
    priority: int = Field(default=2, ge=1, le=3)
    min_rate_kbps: int = Field(..., gt=0, description="Guaranteed bandwidth in kbps")
    max_rate_kbps: int = Field(..., gt=0, description="Burst ceiling in kbps")
    match_ports: List[int] = Field(
        default_factory=list, description="Destination port numbers to match"
    )
    match_dscp: Optional[str] = Field(
        default=None, max_length=10, description="DSCP code point (e.g. EF, AF41)"
    )
    match_protocol: str = Field(default="any", description="tcp | udp | any")


class QoSClassCreate(QoSClassBase):
    pass


class QoSClassUpdate(BaseModel):
    name: Optional[str] = None
    priority: Optional[int] = Field(default=None, ge=1, le=3)
    min_rate_kbps: Optional[int] = Field(default=None, gt=0)
    max_rate_kbps: Optional[int] = Field(default=None, gt=0)
    match_ports: Optional[List[int]] = None
    match_dscp: Optional[str] = None
    match_protocol: Optional[str] = None


class QoSClassResponse(QoSClassBase):
    id: int
    policy_id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# --- QoS Policy ---


class QoSPolicyBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    enabled: bool = True
    interface_name: str = Field(
        ..., min_length=1, max_length=50, description="Linux interface name, e.g. eth0"
    )
    interface_id: Optional[int] = Field(
        default=None, description="FK to network_interfaces (optional)"
    )
    algorithm: QoSAlgorithm = QoSAlgorithm.CAKE
    download_kbps: int = Field(..., gt=0, description="Ingress rate ceiling in kbps")
    upload_kbps: int = Field(..., gt=0, description="Egress rate ceiling in kbps")


class QoSPolicyCreate(QoSPolicyBase):
    # For HTB, caller may supply custom classes; otherwise defaults are created
    classes: List[QoSClassCreate] = Field(
        default_factory=list,
        description="Traffic classes (HTB only). Leave empty for auto-defaults.",
    )


class QoSPolicyUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    enabled: Optional[bool] = None
    algorithm: Optional[QoSAlgorithm] = None
    download_kbps: Optional[int] = Field(default=None, gt=0)
    upload_kbps: Optional[int] = Field(default=None, gt=0)


class QoSPolicyResponse(QoSPolicyBase):
    id: int
    instance_id: int
    applied: bool
    last_applied_at: Optional[datetime]
    apply_error: Optional[str]
    classes: List[QoSClassResponse] = Field(default_factory=list)
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# --- Live statistics returned by the firewall agent ---


class QoSQueueStats(BaseModel):
    """Per-qdisc/queue statistics parsed from tc -s output"""

    qdisc: str
    sent_bytes: int = 0
    sent_pkts: int = 0
    dropped_pkts: int = 0
    overlimits: int = 0
    backlog_bytes: int = 0
    backlog_pkts: int = 0


class QoSStatsResponse(BaseModel):
    policy_id: int
    interface: str
    algorithm: str
    download_kbps: int
    upload_kbps: int
    queues: List[QoSQueueStats] = Field(default_factory=list)
    raw: Optional[Dict[str, Any]] = None  # full tc -s json for advanced display
    collected_at: datetime


# --- Agent payload (sent from API gateway → firewall agent) ---


class QoSApplyRequest(BaseModel):
    """Payload the API gateway POSTs to the firewall agent."""

    policy_id: int
    interface: str
    algorithm: QoSAlgorithm
    download_kbps: int
    upload_kbps: int
    classes: List[QoSClassCreate] = Field(default_factory=list)


class QoSApplyResponse(BaseModel):
    success: bool
    message: str
    applied_at: Optional[datetime] = None


# ============================================================================
# DHCP SCHEMAS - Kea DHCPv4/DHCPv6 Management
# ============================================================================


class DHCPSubnetType(str, Enum):
    V4 = "v4"
    V6 = "v6"


class DHCPServerStatus(str, Enum):
    RUNNING = "running"
    STOPPED = "stopped"
    ERROR = "error"


class DHCPLeaseState(str, Enum):
    ACTIVE = "active"
    EXPIRED = "expired"
    RELEASED = "released"


class DHCPHAType(str, Enum):
    HOT_STANDBY = "hot-standby"
    LOAD_BALANCING = "load-balancing"


class DHCPServerBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    enabled: bool = True
    kea_ctrl_agent_address: str = Field(default="127.0.0.1", max_length=255)
    kea_ctrl_agent_port: int = Field(default=8000, ge=1, le=65535)
    ha_enabled: bool = False
    ha_mode: DHCPHAType = DHCPHAType.HOT_STANDBY
    ha_peer_address: Optional[str] = Field(default=None, max_length=255)
    dhcpv4_enabled: bool = True
    dhcpv6_enabled: bool = False


class DHCPServerCreate(DHCPServerBase):
    pass


class DHCPServerUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    enabled: Optional[bool] = None
    kea_ctrl_agent_address: Optional[str] = None
    kea_ctrl_agent_port: Optional[int] = Field(default=None, ge=1, le=65535)
    ha_enabled: Optional[bool] = None
    ha_mode: Optional[DHCPHAType] = None
    ha_peer_address: Optional[str] = None
    dhcpv4_enabled: Optional[bool] = None
    dhcpv6_enabled: Optional[bool] = None


class DHCPServerResponse(DHCPServerBase):
    id: int
    instance_id: int
    status: DHCPServerStatus
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime
    subnets_count: int = 0

    class Config:
        from_attributes = True


class DHCPSubnetBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    subnet: str = Field(..., min_length=3, max_length=100)
    type: DHCPSubnetType
    interface: Optional[str] = Field(default=None, max_length=50)
    relay_addresses: List[str] = Field(default_factory=list)
    domain_name: Optional[str] = Field(default=None, max_length=255)
    dns_servers: List[str] = Field(default_factory=list)
    ntp_servers: List[str] = Field(default_factory=list)
    routers: List[str] = Field(default_factory=list)
    lease_time_default: int = Field(default=3600, ge=60)
    lease_time_max: int = Field(default=7200, ge=60)
    lease_time_min: int = Field(default=300, ge=60)
    delegated_prefix_length: Optional[int] = Field(default=None, ge=1, le=128)
    enabled: bool = True


class DHCPSubnetCreate(DHCPSubnetBase):
    pass


class DHCPSubnetUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    subnet: Optional[str] = None
    interface: Optional[str] = None
    relay_addresses: Optional[List[str]] = None
    domain_name: Optional[str] = None
    dns_servers: Optional[List[str]] = None
    ntp_servers: Optional[List[str]] = None
    routers: Optional[List[str]] = None
    lease_time_default: Optional[int] = Field(default=None, ge=60)
    lease_time_max: Optional[int] = Field(default=None, ge=60)
    lease_time_min: Optional[int] = Field(default=None, ge=60)
    delegated_prefix_length: Optional[int] = Field(default=None, ge=1, le=128)
    enabled: Optional[bool] = None


class DHCPSubnetResponse(DHCPSubnetBase):
    id: int
    server_id: int
    created_at: datetime
    updated_at: datetime
    pools_count: int = 0
    reservations_count: int = 0
    leases_count: int = 0

    class Config:
        from_attributes = True


class DHCPPoolBase(BaseModel):
    start_address: str = Field(..., min_length=2, max_length=45)
    end_address: str = Field(..., min_length=2, max_length=45)
    type: DHCPSubnetType
    enabled: bool = True


class DHCPPoolCreate(DHCPPoolBase):
    pass


class DHCPPoolUpdate(BaseModel):
    start_address: Optional[str] = None
    end_address: Optional[str] = None
    enabled: Optional[bool] = None


class DHCPPoolResponse(DHCPPoolBase):
    id: int
    subnet_id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DHCPReservationBase(BaseModel):
    hostname: Optional[str] = Field(default=None, max_length=255)
    ip_address: str = Field(..., min_length=2, max_length=45)
    hw_address: str = Field(..., min_length=2, max_length=255)
    type: DHCPSubnetType
    description: Optional[str] = None


class DHCPReservationCreate(DHCPReservationBase):
    pass


class DHCPReservationUpdate(BaseModel):
    hostname: Optional[str] = None
    ip_address: Optional[str] = None
    hw_address: Optional[str] = None
    description: Optional[str] = None


class DHCPReservationResponse(DHCPReservationBase):
    id: int
    subnet_id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DHCPOptionBase(BaseModel):
    option_code: int = Field(..., ge=1, le=65535)
    option_name: str = Field(..., min_length=1, max_length=100)
    option_value: str = Field(..., min_length=1)
    type: DHCPSubnetType


class DHCPOptionCreate(DHCPOptionBase):
    pass


class DHCPOptionUpdate(BaseModel):
    option_code: Optional[int] = Field(default=None, ge=1, le=65535)
    option_name: Optional[str] = None
    option_value: Optional[str] = None


class DHCPOptionResponse(DHCPOptionBase):
    id: int
    subnet_id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DHCPLeaseResponse(BaseModel):
    id: int
    subnet_id: int
    pool_id: Optional[int]
    ip_address: str
    hw_address: Optional[str]
    hostname: Optional[str]
    client_id: Optional[str]
    lease_start: Optional[datetime]
    lease_end: Optional[datetime]
    released_at: Optional[datetime]
    state: DHCPLeaseState
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DHCPLeaseReleaseResponse(BaseModel):
    id: int
    state: DHCPLeaseState
    released_at: datetime


# ============================================================================
# DNS SCHEMAS - BIND9 Management
# ============================================================================


class DNSRecordType(str, Enum):
    A = "A"
    AAAA = "AAAA"
    CNAME = "CNAME"
    MX = "MX"
    NS = "NS"
    PTR = "PTR"
    TXT = "TXT"
    SRV = "SRV"
    CAA = "CAA"
    SOA = "SOA"
    DNSKEY = "DNSKEY"
    DS = "DS"


class DNSZoneType(str, Enum):
    MASTER = "master"
    SLAVE = "slave"
    FORWARD = "forward"
    STUB = "stub"


class DNSRecordBase(BaseModel):
    name: str = Field(..., max_length=255)
    record_type: DNSRecordType
    content: str = Field(..., max_length=2000)
    ttl: int = Field(default=3600, ge=0, le=2147483647)
    priority: int = Field(default=0, ge=0)
    weight: int = Field(default=0, ge=0)
    port: int = Field(default=0, ge=0)
    flags: str = Field(default="0", max_length=10)
    tag: Optional[str] = Field(default=None, max_length=50)
    comment: Optional[str] = None


class DNSRecordCreate(DNSRecordBase):
    pass


class DNSRecordUpdate(BaseModel):
    name: Optional[str] = None
    record_type: Optional[DNSRecordType] = None
    content: Optional[str] = None
    ttl: Optional[int] = Field(default=None, ge=0)
    priority: Optional[int] = Field(default=None, ge=0)
    weight: Optional[int] = Field(default=None, ge=0)
    port: Optional[int] = Field(default=None, ge=0)
    flags: Optional[str] = None
    tag: Optional[str] = None
    comment: Optional[str] = None


class DNSRecordResponse(DNSRecordBase):
    id: int
    zone_id: int
    is_system: bool
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DNSZoneBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = None
    zone_type: DNSZoneType
    is_reverse: bool = False
    reverse_network: Optional[str] = None
    refresh: int = Field(default=3600, ge=60)
    retry: int = Field(default=1800, ge=60)
    expire: int = Field(default=604800, ge=60)
    minimum_ttl: int = Field(default=86400, ge=0)
    enabled: bool = True


class DNSZoneCreate(DNSZoneBase):
    dnssec_enabled: bool = False


class DNSZoneUpdate(BaseModel):
    description: Optional[str] = None
    is_reverse: Optional[bool] = None
    reverse_network: Optional[str] = None
    refresh: Optional[int] = Field(default=None, ge=60)
    retry: Optional[int] = Field(default=None, ge=60)
    expire: Optional[int] = Field(default=None, ge=60)
    minimum_ttl: Optional[int] = Field(default=None, ge=0)
    enabled: Optional[bool] = None
    dnssec_enabled: Optional[bool] = None
    transfer_tsig_key_id: Optional[int] = None


class DNSZoneResponse(DNSZoneBase):
    id: int
    server_id: int
    serial: int
    master_server_address: Optional[str]
    forwarders: List[str]
    dnssec_enabled: bool
    dnssec_algorithm: str
    dnssec_ds_record: Optional[str]
    transfer_tsig_key_id: Optional[int]
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime
    records_count: int = 0

    class Config:
        from_attributes = True


class CreateReverseZoneRequest(BaseModel):
    network: str = Field(..., description="CIDR network, e.g. 192.168.0.0/24 or 2001:db8::/64")
    nameserver: str = Field(..., description="Authoritative nameserver, e.g. ns1.example.com")
    admin_email: str = Field(..., description="Admin contact, e.g. admin@example.com")


class CreatePTRRequest(BaseModel):
    ip_address: str = Field(..., description="IP address, e.g. 192.168.0.10")
    hostname: str = Field(..., description="Target hostname, e.g. server1.example.com")
    ttl: int = Field(default=3600, ge=0)


class DNSServerBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    enabled: bool = True
    listening_addresses: List[str] = Field(default_factory=lambda: ["0.0.0.0", "::"])
    port: int = Field(default=53, ge=1, le=65535)
    is_recursive: bool = True
    is_authoritative: bool = True
    forwarders: List[str] = Field(default_factory=list)
    allow_query: List[str] = Field(default_factory=lambda: ["0.0.0.0/0", "::/0"])
    allow_transfer: List[str] = Field(default_factory=lambda: ["::1", "127.0.0.1"])
    also_notify: List[str] = Field(default_factory=list)
    dnssec_enabled: bool = False


class DNSServerCreate(DNSServerBase):
    pass


class DNSServerUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    enabled: Optional[bool] = None
    listening_addresses: Optional[List[str]] = None
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    is_recursive: Optional[bool] = None
    is_authoritative: Optional[bool] = None
    forwarders: Optional[List[str]] = None
    allow_query: Optional[List[str]] = None
    allow_transfer: Optional[List[str]] = None
    also_notify: Optional[List[str]] = None
    dnssec_enabled: Optional[bool] = None


class DNSServerResponse(DNSServerBase):
    id: int
    instance_id: int
    status: str
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime
    zones_count: int = 0

    class Config:
        from_attributes = True


class DNSZoneSlaveResponse(BaseModel):
    id: int
    zone_id: int
    master_server_address: str
    tsig_key_id: Optional[int]
    last_transfer: Optional[datetime]
    last_serial: int
    transfer_status: str
    transfer_error: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class BulkRecordImport(BaseModel):
    records: List[DNSRecordCreate] = Field(..., max_length=500)


class BulkRecordUpdateRequest(BaseModel):
    record_ids: List[int] = Field(..., min_length=1, max_length=500)
    changes: DNSRecordUpdate


class BulkRecordDeleteRequest(BaseModel):
    record_ids: List[int] = Field(..., min_length=1, max_length=500)


class BulkRecordDeleteResponse(BaseModel):
    deleted_count: int
    record_ids: List[int]


class TSIGAlgorithm(str, Enum):
    HMAC_SHA256 = "hmac-sha256"
    HMAC_SHA512 = "hmac-sha512"


# Hostname labels for TSIG key names — mirrors the dns-agent's
# payloads._HOSTNAME_LABEL (the two packages cannot share code).
_TSIG_HOSTNAME_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


class DNSTSIGKeyBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    algorithm: TSIGAlgorithm = TSIGAlgorithm.HMAC_SHA256
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _name_must_be_domain_name(cls, value: str) -> str:
        # Mirrors the agent's _require_domain_name: the agent permanently 422s
        # trailing-dot names, underscores and spaced labels, so storing them
        # here would poison every later deploy for that server (no rename
        # endpoint — remediation is delete-and-recreate).
        if not value or len(value) > 253 or value.startswith(".") or value.endswith("."):
            raise ValueError(f"invalid domain name: {value!r}")
        for label in value.split("."):
            if not _TSIG_HOSTNAME_LABEL.match(label):
                raise ValueError(f"invalid domain name label {label!r} in {value!r}")
        return value


class DNSTSIGKeyCreate(DNSTSIGKeyBase):
    secret: Optional[str] = None

    @field_validator("secret")
    @classmethod
    def _secret_must_be_base64(cls, value: Optional[str]) -> Optional[str]:
        # Mirrors the agent's TSIGKeyPayload.secret validator: the agent 422s
        # on non-base64, so storing e.g. "hunter2" here would poison every
        # later deploy for that server.
        if value is None:
            return value
        if not value:
            raise ValueError("TSIG secret must not be empty")
        try:
            base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise ValueError(f"TSIG secret is not valid base64: {value!r}") from exc
        return value


class DNSTSIGKeyRotate(BaseModel):
    algorithm: TSIGAlgorithm = TSIGAlgorithm.HMAC_SHA256


class DNSTSIGKeyResponse(DNSTSIGKeyBase):
    id: int
    server_id: int
    secret: str
    rotated_at: Optional[datetime]
    created_by: Optional[int]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DNSSECRolloverRequest(BaseModel):
    key_type: str = Field(..., pattern="^(KSK|ZSK)$")
    algorithm: str = Field(default="ECDSAP256SHA256")
    key_size: int = Field(default=256, ge=128, le=8192)


class DNSSECKeyResponse(BaseModel):
    id: int
    zone_id: int
    key_type: str
    algorithm: str
    key_size: int
    key_tag: Optional[int]
    public_key_path: Optional[str]
    private_key_path: Optional[str]
    public_dnskey: Optional[str]
    ds_record: Optional[str]
    is_active: bool
    activated_at: Optional[datetime]
    rotated_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
