from sqlalchemy import (
    Column,
    Integer,
    BigInteger,
    String,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    Text,
    Float,
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship
from datetime import datetime

Base = declarative_base()


class Instance(Base):
    """Managed viswall instances"""

    __tablename__ = "instances"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    hostname = Column(String(255), nullable=False)
    api_endpoint = Column(String(500), nullable=False)
    api_key = Column(String(255), nullable=False)
    status = Column(String(20), default="active")  # active, inactive, error, maintenance
    last_seen = Column(DateTime, default=datetime.utcnow)
    capabilities = Column(JSON, default=list)  # ["mail", "firewall", "vpn"]
    config = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class User(Base):
    """User accounts with role-based access"""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(100), unique=True, nullable=False)
    email = Column(String(255), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=True)  # null for LDAP/AD users
    auth_backend = Column(String(20), default="local")  # local, ldap, ad
    role = Column(String(20), default="user")  # superadmin, admin, user, readonly
    is_active = Column(Boolean, default=True)
    instances = Column(JSON, default=list)  # Instance IDs user can access
    preferences = Column(JSON, default=dict)
    last_login = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AuditLog(Base):
    """Audit trail for all changes"""

    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    instance_id = Column(Integer, ForeignKey("instances.id", ondelete="SET NULL"))
    action = Column(String(50), nullable=False)  # create, update, delete, login
    resource_type = Column(String(50), nullable=False)  # firewall_rule, user, etc.
    resource_id = Column(String(100))
    old_value = Column(JSON)
    new_value = Column(JSON)
    ip_address = Column(String(45))
    timestamp = Column(DateTime, default=datetime.utcnow)


class FirewallRule(Base):
    """Firewall rules stored centrally"""

    __tablename__ = "firewall_rules"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"))
    name = Column(String(100), nullable=False)
    description = Column(Text)
    enabled = Column(Boolean, default=True)

    # Rule definition
    source_type = Column(String(20))  # any, host, network, range
    source_value = Column(String(255))
    dest_type = Column(String(20))
    dest_value = Column(String(255))
    service_protocol = Column(String(10))  # tcp, udp, icmp, any
    service_ports = Column(String(100))

    action = Column(String(10), default="accept")  # accept, drop, reject
    log_enabled = Column(Boolean, default=False)
    limit = Column(String(255))  # rate limit, e.g. "10/minute burst 5 packets"
    order_index = Column(Integer, default=0)

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class NATRule(Base):
    """NAT rules for source/destination NAT"""
    __tablename__ = "nat_rules"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"))
    name = Column(String(100), nullable=False)
    description = Column(Text)
    enabled = Column(Boolean, default=True)

    type = Column(String(20), default="snat")  # snat, dnat, masquerade
    interface = Column(String(50))
    source_network = Column(String(100))
    dest_network = Column(String(100))
    to_source = Column(String(100))
    to_destination = Column(String(100))
    service_protocol = Column(String(10))
    service_ports = Column(String(100))

    order_index = Column(Integer, default=0)
    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class NetworkInterface(Base):
    """Network interface configuration"""

    __tablename__ = "network_interfaces"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"))
    name = Column(String(50), nullable=False)  # eth0, eth1, etc.
    type = Column(String(20))  # wan, lan, dmz, other

    # IP Configuration
    config_type = Column(String(20), default="dhcp")  # dhcp, static
    ip_address = Column(String(45))
    netmask = Column(String(45))
    gateway = Column(String(45))
    mtu = Column(Integer)
    ipv6_address = Column(String(45))
    ipv6_gateway = Column(String(45))
    dns_servers = Column(JSON)  # list of nameserver strings
    routes = Column(JSON)  # list of {"to": CIDR, "via": gw|null, "on_link": bool}

    # Traffic shaping
    bandwidth_in = Column(Integer)  # kbps
    bandwidth_out = Column(Integer)

    description = Column(String(255))
    enabled = Column(Boolean, default=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MailDomain(Base):
    """Email domains managed by the system"""

    __tablename__ = "mail_domains"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"))
    domain = Column(String(255), nullable=False)
    enabled = Column(Boolean, default=True)

    # Security settings
    spam_filter_enabled = Column(Boolean, default=True)
    virus_scan_enabled = Column(Boolean, default=True)
    dkim_enabled = Column(Boolean, default=True)
    dmarc_enabled = Column(Boolean, default=True)
    spf_enabled = Column(Boolean, default=True)

    # LLM classification
    llm_enabled = Column(Boolean, default=False)
    llm_config = Column(JSON, default=dict)

    # Groupware (SOGo integration)
    groupware_enabled = Column(Boolean, default=False)

    # MTA forwarding: when enabled, all mail for the domain is SMTP-forwarded
    # to mta_forward_host:mta_forward_port instead of local delivery.
    mta_forward_enabled = Column(Boolean, default=False, server_default="false", nullable=False)
    mta_forward_host = Column(String(255), nullable=True)
    mta_forward_port = Column(Integer, default=25, server_default="25", nullable=False)

    # DKIM signing key material (selector published in DNS; keys stored PEM)
    dkim_selector = Column(String(63), nullable=False, default="viswall", server_default="viswall")
    dkim_public_key = Column(Text, nullable=True)
    dkim_private_key = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MailUser(Base):
    """Email users"""

    __tablename__ = "mail_users"

    id = Column(Integer, primary_key=True)
    domain_id = Column(Integer, ForeignKey("mail_domains.id", ondelete="CASCADE"))
    username = Column(String(100), nullable=False)
    password_hash = Column(String(255))
    full_name = Column(String(255))
    quota_bytes = Column(BigInteger, default=1073741824)  # 1GB default
    quota_used = Column(BigInteger, default=0)
    enabled = Column(Boolean, default=True)

    # Delivery options
    forward_to = Column(JSON, default=list)
    vacation_enabled = Column(Boolean, default=False)
    vacation_message = Column(Text)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MailMessage(Base):
    """Individual emails received and their LLM classification results"""

    __tablename__ = "mail_messages"

    id = Column(Integer, primary_key=True)
    domain_id = Column(Integer, ForeignKey("mail_domains.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id = Column(String(255), unique=True, nullable=False)
    sender = Column(String(255), nullable=False)
    recipients = Column(JSON, default=list)
    subject = Column(String(500))
    size_bytes = Column(Integer)
    body_preview = Column(Text)

    # Spam/virus scanning results
    spam_score = Column(Float)
    virus_status = Column(String(20))

    # LLM classification
    llm_category = Column(String(50), index=True)
    llm_confidence = Column(Float)
    llm_reason = Column(Text)
    llm_provider = Column(String(20))
    llm_model = Column(String(50))
    classified_at = Column(DateTime)

    # Action tracking
    action_taken = Column(String(20), default="pending")
    action_reason = Column(Text)
    action_taken_at = Column(DateTime)
    action_taken_by = Column(Integer, ForeignKey("users.id"))

    status = Column(String(20), default="pending", index=True)
    received_at = Column(DateTime, default=datetime.utcnow, index=True)


class MetricSnapshot(Base):
    """Time-series metrics from instances"""

    __tablename__ = "metric_snapshots"
    __table_args__ = (
        Index("ix_metric_snapshots_instance_timestamp", "instance_id", "timestamp"),
    )

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id", ondelete="CASCADE"))
    timestamp = Column(DateTime, default=datetime.utcnow)

    # System metrics (byte counters exceed int32 for realistic volumes)
    cpu_percent = Column(Float)
    memory_percent = Column(Float)
    memory_used_bytes = Column(BigInteger)
    memory_total_bytes = Column(BigInteger)
    disk_percent = Column(Float)
    disk_used_bytes = Column(BigInteger)
    disk_total_bytes = Column(BigInteger)

    # Network metrics (stored as JSON for flexibility)
    interface_stats = Column(
        JSON
    )  # [{"name": "eth0", "rx_bytes": ..., "tx_bytes": ...}]

    # Mail metrics
    mail_queue_size = Column(Integer)
    mail_inbound_count = Column(Integer)
    mail_outbound_count = Column(Integer)
    mail_spam_count = Column(Integer)
    mail_virus_count = Column(Integer)


class RoutingRule(Base):
    """Policy-based routing rules"""

    __tablename__ = "routing_rules"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"))
    name = Column(String(100), nullable=False)
    enabled = Column(Boolean, default=True)

    # Match conditions
    source_network = Column(String(50))
    dest_network = Column(String(50))
    service = Column(String(100))
    inbound_interface = Column(String(50))

    # Action
    gateway = Column(String(45))
    outbound_interface = Column(String(50))
    mark = Column(Integer)  # fwmark for traffic shaping

    order_index = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ============================================================================
# VPN MODELS - Modern and Legacy Protocol Support
# ============================================================================


class VPNServer(Base):
    """VPN server configurations - multi-protocol support"""

    __tablename__ = "vpn_servers"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"))

    # Basic info
    name = Column(String(100), nullable=False)
    description = Column(Text)
    enabled = Column(Boolean, default=True)

    # Protocol: wireguard, ipsec, openvpn, pptp, l2tp
    protocol = Column(String(20), nullable=False)

    # Network configuration
    listen_address = Column(String(45), default="0.0.0.0")
    listen_port = Column(Integer)
    network_cidr = Column(String(50))  # VPN subnet (e.g., 10.200.0.0/24)
    ipv6_tunnel_network = Column(String(50))  # IPv6 VPN subnet (e.g., fd00:200::/64)

    # DNS and routing
    dns_servers = Column(JSON, default=list)
    push_routes = Column(JSON, default=list)  # Routes to push to clients
    internet_redirect = Column(
        Boolean, default=False
    )  # Redirect all traffic through VPN

    # Outgoing tunnel (WireGuard client / site-to-site mode).
    # tunnel_type: "server" (default, legacy server mode), "client",
    # "site-to-site" (this instance dials a remote peer).
    # SECURITY POSTURE: private_key is stored ONLY for client / site-to-site
    # tunnels and is plaintext at rest in Postgres — the same posture as
    # Instance.api_key today. NEVER commit real key material to the repo
    # (use a clearly fake value in test fixtures; see .gitleaksignore).
    tunnel_type = Column(String(20), default="server")  # server|client|site-to-site
    endpoint = Column(String(255))  # remote endpoint, e.g. base0.example:51820
    peer_public_key = Column(String(255))  # remote peer's WireGuard public key
    allowed_ips = Column(String(500))  # e.g. "10.80.0.0/16"
    persistent_keepalive = Column(Integer, default=25)
    local_address = Column(String(45))  # local tunnel address, e.g. 10.80.0.2/32
    private_key = Column(String(255))  # see at-rest-plaintext note above

    # Protocol-specific configuration stored as JSON
    config = Column(JSON, default=dict)

    # Crypto settings (protocol-specific)
    cipher = Column(String(50))
    digest = Column(String(50))

    # Status
    status = Column(String(20), default="stopped")  # running, stopped, error
    # Set by the metrics collector when a running server is first observed.
    started_at = Column(DateTime, nullable=True)
    connected_clients = Column(Integer, default=0)
    bytes_received = Column(BigInteger, default=0)
    bytes_sent = Column(BigInteger, default=0)

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class VPNClient(Base):
    """VPN client configurations (for site-to-site or user clients)"""

    __tablename__ = "vpn_clients"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("vpn_servers.id"))

    # Client identification
    name = Column(String(100), nullable=False)
    description = Column(Text)
    enabled = Column(Boolean, default=True)

    # Client type: user (road warrior), site (site-to-site), service
    client_type = Column(String(20), default="user")

    # Authentication
    auth_type = Column(String(20), default="cert")  # cert, password, sso, psk

    # Credentials (encrypted or references)
    public_key = Column(Text)  # For WireGuard
    certificate = Column(Text)  # For OpenVPN/IPsec
    private_key_ref = Column(String(255))  # Reference to secure storage
    psk = Column(String(512))  # Pre-shared key for IPsec/L2TP

    # Client addressing
    assigned_ip = Column(String(45))  # Static assignment (optional)

    # Access control
    allowed_ips = Column(JSON, default=list)  # Allowed source IPs
    push_routes_override = Column(JSON, default=list)

    # User association (for user-type clients)
    user_id = Column(Integer, ForeignKey("users.id"))

    # Connection tracking
    last_connected = Column(DateTime)
    last_ip = Column(String(45))
    connection_count = Column(Integer, default=0)
    bytes_received = Column(BigInteger, default=0)
    bytes_sent = Column(BigInteger, default=0)

    # QR code / config file for mobile clients
    config_qr = Column(Text)
    config_file = Column(Text)  # Base64 encoded config

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class VPNConnection(Base):
    """Active and historical VPN connections"""

    __tablename__ = "vpn_connections"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("vpn_servers.id"))
    client_id = Column(Integer, ForeignKey("vpn_clients.id"))

    # Connection details
    protocol = Column(String(20))
    client_ip = Column(String(45))  # Real client IP
    virtual_ip = Column(String(45))  # Assigned VPN IP

    # Timestamps
    connected_at = Column(DateTime, default=datetime.utcnow)
    disconnected_at = Column(DateTime)
    duration_seconds = Column(Integer)

    # Data transfer
    bytes_received = Column(BigInteger, default=0)
    bytes_sent = Column(BigInteger, default=0)

    # Status
    status = Column(String(20), default="active")  # active, disconnected, error
    disconnect_reason = Column(String(100))


class WireGuardPeer(Base):
    """WireGuard-specific peer configuration (optimized table)"""

    __tablename__ = "wireguard_peers"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("vpn_servers.id"))
    client_id = Column(Integer, ForeignKey("vpn_clients.id"))

    # WireGuard specific
    public_key = Column(String(255), nullable=False, unique=True)
    preshared_key = Column(String(512))

    # AllowedIPs in WireGuard format
    allowed_ips = Column(String(500), default="0.0.0.0/0, ::/0")

    # Persistent keepalive (seconds)
    persistent_keepalive = Column(Integer, default=25)

    # QoS
    bandwidth_limit_in = Column(Integer)  # kbps
    bandwidth_limit_out = Column(Integer)


class IPSecTunnel(Base):
    """IPsec tunnel configurations (IKEv2, IKEv1)"""

    __tablename__ = "ipsec_tunnels"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("vpn_servers.id"))
    client_id = Column(Integer, ForeignKey("vpn_clients.id"))

    # IPsec specifics
    tunnel_type = Column(String(20), default="ikev2")  # ikev2, ikev1

    # Phase 1 (IKE)
    ike_encryption = Column(String(50), default="aes256")
    ike_integrity = Column(String(50), default="sha256")
    ike_dh_group = Column(String(50), default="modp2048")
    ike_lifetime = Column(Integer, default=86400)

    # Phase 2 (ESP)
    esp_encryption = Column(String(50), default="aes256")
    esp_integrity = Column(String(50), default="sha256")
    esp_dh_group = Column(String(50))  # For PFS
    esp_lifetime = Column(Integer, default=3600)

    # Authentication
    auth_method = Column(String(20), default="cert")  # cert, psk, eap
    local_id = Column(String(255))
    remote_id = Column(String(255))

    # Dead Peer Detection
    dpd_enabled = Column(Boolean, default=True)
    dpd_interval = Column(Integer, default=30)
    dpd_timeout = Column(Integer, default=120)


class OpenVPNConfig(Base):
    """OpenVPN-specific configurations"""

    __tablename__ = "openvpn_configs"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("vpn_servers.id"))

    # Protocol mode
    mode = Column(String(20), default="tun")  # tun (layer 3), tap (layer 2)
    topology = Column(String(20), default="subnet")  # subnet, net30, p2p

    # Crypto
    cipher = Column(String(50), default="AES-256-GCM")
    auth_digest = Column(String(50), default="SHA256")
    tls_version_min = Column(String(10), default="1.2")

    # Compression
    compression = Column(String(20))  # lz4, lzo, stub-v2

    # Connection settings
    keepalive = Column(String(20), default="10 120")  # ping/ping-restart
    max_clients = Column(Integer, default=1024)

    # Certificate settings
    ca_cert = Column(Text)
    server_cert = Column(Text)
    server_key = Column(Text)
    crl = Column(Text)  # Certificate Revocation List

    # Advanced options
    duplicate_cn = Column(Boolean, default=False)  # Allow multiple connections per cert
    client_to_client = Column(Boolean, default=False)

    # Plugin configs (auth, etc.)
    plugins = Column(JSON, default=list)


class VPNRoute(Base):
    """VPN-specific routing rules (split tunneling, etc.)"""

    __tablename__ = "vpn_routes"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("vpn_servers.id"))

    # Route definition
    destination = Column(String(50), nullable=False)  # CIDR
    gateway = Column(String(45))
    metric = Column(Integer, default=0)

    # Scope
    apply_to_all = Column(Boolean, default=True)
    specific_clients = Column(JSON, default=list)  # Client IDs if not all

    # Description
    description = Column(String(255))

    order_index = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


# ============================================================================
# TRAFFIC SHAPING / QoS MODELS
# ============================================================================


class QoSPolicy(Base):
    """QoS policy attached to a network interface on an instance.

    One policy per interface; algorithm determines how tc is configured:
      - cake     : single-qdisc, best for home/SMB (default)
      - fq_codel : fair-queueing CoDel, lower overhead
      - htb      : hierarchical token bucket, supports per-class priorities
    """

    __tablename__ = "qos_policies"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"), nullable=False)
    interface_id = Column(Integer, ForeignKey("network_interfaces.id"), nullable=True)

    # Human-readable label (auto-filled from interface name if blank)
    name = Column(String(100), nullable=False)
    description = Column(Text)
    enabled = Column(Boolean, default=True)

    # tc algorithm
    algorithm = Column(String(20), default="cake")  # cake | fq_codel | htb

    # Bandwidth limits (kbps); 0 = unlimited
    download_kbps = Column(Integer, nullable=False)
    upload_kbps = Column(Integer, nullable=False)

    # Cached interface name so the policy stays useful even if
    # NetworkInterface row is deleted
    interface_name = Column(String(50), nullable=False)

    # Deployment state written back by the agent
    applied = Column(Boolean, default=False)
    last_applied_at = Column(DateTime)
    apply_error = Column(Text)

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    classes = relationship(
        "QoSClass",
        back_populates="policy",
        cascade="all, delete-orphan",
        order_by="QoSClass.priority",
    )


class QoSClass(Base):
    """Traffic class within an HTB QoS policy.

    Only used when QoSPolicy.algorithm == 'htb'.  Pre-populated with
    three sensible defaults (VoIP/SSH, General, Bulk) when a policy is
    created; the administrator can customise or delete them.
    """

    __tablename__ = "qos_classes"

    id = Column(Integer, primary_key=True)
    policy_id = Column(Integer, ForeignKey("qos_policies.id"), nullable=False)

    name = Column(String(50), nullable=False)  # e.g. "VoIP", "General", "Bulk"
    priority = Column(Integer, default=2)  # 1 = highest, 3 = lowest

    # Bandwidth allocation (kbps); ceil defaults to policy ceiling
    min_rate_kbps = Column(Integer, nullable=False)
    max_rate_kbps = Column(Integer, nullable=False)

    # Traffic matching (any field may be NULL = match-all)
    match_ports = Column(JSON, default=list)  # list[int]
    match_dscp = Column(String(10))  # e.g. "EF", "AF41"
    match_protocol = Column(String(10), default="any")  # tcp | udp | any

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationship back to policy
    policy = relationship("QoSPolicy", back_populates="classes")


# ============================================================================
# LLM PROVIDER REGISTRY
# ============================================================================


class LLMProvider(Base):
    """Configured LLM providers (OpenAI, Anthropic, Ollama, custom)"""

    __tablename__ = "llm_providers"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    provider_type = Column(String(20), nullable=False)  # openai, anthropic, ollama, custom
    base_url = Column(String(500), nullable=True)
    api_key = Column(String(500), nullable=True)
    is_enabled = Column(Boolean, default=True)
    is_default = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    models = relationship("LLMModel", back_populates="provider", cascade="all, delete-orphan")
    use_case_configs = relationship("LLMUseCaseConfig", back_populates="provider")


class LLMModel(Base):
    """Models available per provider"""

    __tablename__ = "llm_models"

    id = Column(Integer, primary_key=True)
    provider_id = Column(Integer, ForeignKey("llm_providers.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(100), nullable=False)  # model identifier, e.g. gpt-4, llama3.2
    display_name = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    max_tokens = Column(Integer, nullable=True)
    supports_vision = Column(Boolean, nullable=False, server_default="false", default=False)
    is_enabled = Column(Boolean, nullable=False, server_default="true", default=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    provider = relationship("LLMProvider", back_populates="models")
    use_case_configs = relationship("LLMUseCaseConfig", back_populates="model")


class LLMUseCaseConfig(Base):
    """Per-use-case LLM configuration (email classification, assistant chat, etc.)"""

    __tablename__ = "llm_use_case_configs"

    id = Column(Integer, primary_key=True)
    use_case = Column(String(50), nullable=False, unique=True)  # email_classification, assistant_chat, security_audit
    provider_id = Column(Integer, ForeignKey("llm_providers.id"), nullable=True)
    model_id = Column(Integer, ForeignKey("llm_models.id"), nullable=True)

    # Generation parameters
    temperature = Column(Float, default=0.3)
    max_tokens = Column(Integer, default=500)
    top_p = Column(Float, default=1.0)
    system_prompt = Column(Text, nullable=True)
    timeout_seconds = Column(Integer, default=30)

    is_enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    provider = relationship("LLMProvider", back_populates="use_case_configs")
    model = relationship("LLMModel", back_populates="use_case_configs")


class LdapConfig(Base):
    """Persisted LDAP/AD connection settings (singleton row, key='default')"""

    __tablename__ = "ldap_config"

    id = Column(Integer, primary_key=True)
    key = Column(String(20), nullable=False, unique=True)  # singleton marker, always "default"
    server_url = Column(String(500), nullable=False)
    bind_dn = Column(String(255), nullable=False)
    bind_password = Column(String(500), nullable=False)  # plaintext, precedent: LLMProvider.api_key
    base_dn = Column(String(255), nullable=False)
    user_filter = Column(String(255), nullable=False, default="(objectClass=person)")
    group_filter = Column(String(255), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ============================================================================
# DHCP MODELS - Kea DHCPv4/DHCPv6 Management
# ============================================================================


class DHCPServer(Base):
    """DHCP server configuration (Kea instance on a managed instance)."""

    __tablename__ = "dhcp_servers"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"), nullable=False)

    name = Column(String(100), nullable=False)
    description = Column(Text)

    enabled = Column(Boolean, default=True)
    status = Column(String(20), default="stopped")  # running, stopped, error

    kea_ctrl_agent_address = Column(String(255), default="127.0.0.1")
    kea_ctrl_agent_port = Column(Integer, default=8000)

    ha_enabled = Column(Boolean, default=False)
    ha_mode = Column(String(20), default="hot-standby")  # hot-standby, load-balancing
    ha_peer_address = Column(String(255))

    dhcpv4_enabled = Column(Boolean, default=True)
    dhcpv6_enabled = Column(Boolean, default=False)

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    subnets = relationship(
        "DHCPSubnet", back_populates="server", cascade="all, delete-orphan"
    )


class DHCPSubnet(Base):
    """DHCP subnet definition for IPv4 or IPv6."""

    __tablename__ = "dhcp_subnets"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("dhcp_servers.id"), nullable=False)

    name = Column(String(100), nullable=False)
    description = Column(Text)
    subnet = Column(String(100), nullable=False)
    type = Column(String(10), nullable=False)  # v4, v6

    interface = Column(String(50))
    relay_addresses = Column(JSON, default=list)

    domain_name = Column(String(255))
    dns_servers = Column(JSON, default=list)
    ntp_servers = Column(JSON, default=list)
    routers = Column(JSON, default=list)

    lease_time_default = Column(Integer, default=3600)
    lease_time_max = Column(Integer, default=7200)
    lease_time_min = Column(Integer, default=300)

    delegated_prefix_length = Column(Integer)

    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    server = relationship("DHCPServer", back_populates="subnets")
    pools = relationship(
        "DHCPPool", back_populates="subnet_ref", cascade="all, delete-orphan"
    )
    reservations = relationship(
        "DHCPReservation", back_populates="subnet_ref", cascade="all, delete-orphan"
    )
    options = relationship(
        "DHCPOption", back_populates="subnet_ref", cascade="all, delete-orphan"
    )
    leases = relationship(
        "DHCPLease", back_populates="subnet_ref", cascade="all, delete-orphan"
    )


class DHCPPool(Base):
    """Dynamic allocation pool inside a DHCP subnet."""

    __tablename__ = "dhcp_pools"

    id = Column(Integer, primary_key=True)
    subnet_id = Column(Integer, ForeignKey("dhcp_subnets.id"), nullable=False)

    start_address = Column(String(45), nullable=False)
    end_address = Column(String(45), nullable=False)
    type = Column(String(10), nullable=False)  # v4, v6

    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    subnet_ref = relationship("DHCPSubnet", back_populates="pools")


class DHCPReservation(Base):
    """Static DHCP reservation."""

    __tablename__ = "dhcp_reservations"

    id = Column(Integer, primary_key=True)
    subnet_id = Column(Integer, ForeignKey("dhcp_subnets.id"), nullable=False)

    hostname = Column(String(255))
    ip_address = Column(String(45), nullable=False)
    hw_address = Column(String(255), nullable=False)  # MAC for v4, DUID for v6
    type = Column(String(10), nullable=False)  # v4, v6
    description = Column(Text)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    subnet_ref = relationship("DHCPSubnet", back_populates="reservations")


class DHCPOption(Base):
    """Custom DHCP option attached to a subnet."""

    __tablename__ = "dhcp_options"

    id = Column(Integer, primary_key=True)
    subnet_id = Column(Integer, ForeignKey("dhcp_subnets.id"), nullable=False)

    option_code = Column(Integer, nullable=False)
    option_name = Column(String(100), nullable=False)
    option_value = Column(Text, nullable=False)
    type = Column(String(10), nullable=False)  # v4, v6

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    subnet_ref = relationship("DHCPSubnet", back_populates="options")


class DHCPLease(Base):
    """Lease state cache synchronized from Kea."""

    __tablename__ = "dhcp_leases"

    id = Column(Integer, primary_key=True)
    subnet_id = Column(Integer, ForeignKey("dhcp_subnets.id"), nullable=False)
    pool_id = Column(Integer, ForeignKey("dhcp_pools.id"))

    ip_address = Column(String(45), nullable=False)
    hw_address = Column(String(255))
    hostname = Column(String(255))
    client_id = Column(String(255))

    lease_start = Column(DateTime)
    lease_end = Column(DateTime)
    released_at = Column(DateTime)
    state = Column(String(20), default="active")  # active, expired, released

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    subnet_ref = relationship("DHCPSubnet", back_populates="leases")


# ============================================================================
# DNS MODELS - BIND9 Server Management
# ============================================================================


class DNSServer(Base):
    """DNS server configuration (BIND9 instance on a managed instance)."""

    __tablename__ = "dns_servers"

    id = Column(Integer, primary_key=True)
    instance_id = Column(Integer, ForeignKey("instances.id"), nullable=False)

    name = Column(String(100), nullable=False)
    description = Column(Text)

    enabled = Column(Boolean, default=True)
    status = Column(String(20), default="stopped")  # running, stopped, error

    listening_addresses = Column(JSON, default=list)
    port = Column(Integer, default=53)

    is_recursive = Column(Boolean, default=True)
    is_authoritative = Column(Boolean, default=True)

    forwarders = Column(JSON, default=list)

    allow_query = Column(JSON, default=lambda: ["0.0.0.0/0", "::/0"])
    allow_transfer = Column(JSON, default=lambda: ["::1", "127.0.0.1"])
    also_notify = Column(JSON, default=list)

    dnssec_enabled = Column(Boolean, default=False)

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    zones = relationship(
        "DNSZone", back_populates="server", cascade="all, delete-orphan"
    )
    tsig_keys = relationship(
        "DNSTSIGKey", back_populates="server", cascade="all, delete-orphan"
    )


class DNSZone(Base):
    """DNS zone configuration."""

    __tablename__ = "dns_zones"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("dns_servers.id"), nullable=False)

    name = Column(String(255), nullable=False)
    description = Column(Text)

    zone_type = Column(String(20), nullable=False)  # master, slave, forward, stub
    is_reverse = Column(Boolean, default=False)
    reverse_network = Column(String(50))

    serial = Column(Integer, default=1)
    refresh = Column(Integer, default=3600)
    retry = Column(Integer, default=1800)
    expire = Column(Integer, default=604800)
    minimum_ttl = Column(Integer, default=86400)

    master_server_address = Column(String(255))
    forwarders = Column(JSON, default=list)

    dnssec_enabled = Column(Boolean, default=False)
    dnssec_algorithm = Column(String(20), default="ECDSAP256SHA256")
    dnssec_ksk_size = Column(Integer, default=256)
    dnssec_zsk_size = Column(Integer, default=256)
    dnssec_ds_record = Column(Text)

    enabled = Column(Boolean, default=True)
    transfer_tsig_key_id = Column(Integer, ForeignKey("dns_tsig_keys.id"))

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    records = relationship(
        "DNSRecord", back_populates="zone", cascade="all, delete-orphan"
    )
    dnssec_keys = relationship(
        "DNSSECKey", back_populates="zone", cascade="all, delete-orphan"
    )
    server = relationship("DNSServer", back_populates="zones")
    transfer_tsig_key = relationship("DNSTSIGKey", foreign_keys=[transfer_tsig_key_id])


class DNSRecord(Base):
    """DNS resource records within a zone."""

    __tablename__ = "dns_records"

    id = Column(Integer, primary_key=True)
    zone_id = Column(Integer, ForeignKey("dns_zones.id"), nullable=False)

    name = Column(String(255), nullable=False)
    record_type = Column(String(10), nullable=False)  # A, AAAA, CNAME, MX, NS, TXT, SRV, PTR, CAA, DNSKEY, DS, SOA
    content = Column(Text, nullable=False)

    ttl = Column(Integer, default=3600)
    priority = Column(Integer, default=0)
    weight = Column(Integer, default=0)
    port = Column(Integer, default=0)
    flags = Column(String(10), default="0")
    tag = Column(String(50))

    is_system = Column(Boolean, default=False)
    comment = Column(Text)

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    zone = relationship("DNSZone", back_populates="records")


class DNSZoneSlave(Base):
    """Tracks zone transfer status for slave zones."""

    __tablename__ = "dns_zone_slaves"

    id = Column(Integer, primary_key=True)
    zone_id = Column(Integer, ForeignKey("dns_zones.id"), nullable=False)
    master_server_address = Column(String(255), nullable=False)
    tsig_key_id = Column(Integer, ForeignKey("dns_tsig_keys.id"))

    last_transfer = Column(DateTime)
    last_serial = Column(Integer, default=0)
    transfer_status = Column(String(20), default="idle")  # idle, transferring, success, failed
    transfer_error = Column(Text)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DNSTSIGKey(Base):
    """TSIG keys used for secure AXFR/IXFR zone transfers."""

    __tablename__ = "dns_tsig_keys"

    id = Column(Integer, primary_key=True)
    server_id = Column(Integer, ForeignKey("dns_servers.id"), nullable=False)

    name = Column(String(100), nullable=False)
    algorithm = Column(String(50), default="hmac-sha256")
    secret = Column(Text, nullable=False)
    is_active = Column(Boolean, default=True)
    rotated_at = Column(DateTime)

    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    server = relationship("DNSServer", back_populates="tsig_keys")


class DNSSECKey(Base):
    """DNSSEC key material metadata for KSK/ZSK lifecycle tracking."""

    __tablename__ = "dnssec_keys"

    id = Column(Integer, primary_key=True)
    zone_id = Column(Integer, ForeignKey("dns_zones.id"), nullable=False)

    key_type = Column(String(10), nullable=False)  # KSK, ZSK
    algorithm = Column(String(30), nullable=False)
    key_size = Column(Integer, nullable=False)
    key_tag = Column(Integer)
    public_key_path = Column(String(500))
    private_key_path = Column(String(500))
    public_dnskey = Column(Text)
    ds_record = Column(Text)
    is_active = Column(Boolean, default=True)
    activated_at = Column(DateTime, default=datetime.utcnow)
    rotated_at = Column(DateTime)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    zone = relationship("DNSZone", back_populates="dnssec_keys")


class MailAlias(Base):
    """Email aliases and catch-alls: (source, domain) -> destination address.

    source is a local-part, or '*' for a domain catch-all. One row per destination
    (multi-target aliases = multiple rows). destination may be a local mailbox
    address or an external address.
    """

    __tablename__ = "mail_aliases"

    id = Column(Integer, primary_key=True)
    domain_id = Column(Integer, ForeignKey("mail_domains.id", ondelete="CASCADE"), nullable=False, index=True)
    source = Column(String(255), nullable=False, index=True)
    destination = Column(String(255), nullable=False)
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
