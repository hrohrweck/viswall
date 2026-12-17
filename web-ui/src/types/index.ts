export enum AuthBackend {
  LOCAL = 'local',
  LDAP = 'ldap',
  ACTIVE_DIRECTORY = 'ad',
}

export enum UserRole {
  SUPERADMIN = 'superadmin',
  ADMIN = 'admin',
  USER = 'user',
  READONLY = 'readonly',
}

export enum InstanceStatus {
  ACTIVE = 'active',
  INACTIVE = 'inactive',
  ERROR = 'error',
  MAINTENANCE = 'maintenance',
}

export enum FirewallAction {
  ACCEPT = 'accept',
  DROP = 'drop',
  REJECT = 'reject',
}

export enum NATType {
  SNAT = 'snat',
  DNAT = 'dnat',
  MASQUERADE = 'masquerade',
}

export enum VPNProtocol {
  WIREGUARD = 'wireguard',
  IPSEC = 'ipsec',
  OPENVPN = 'openvpn',
  PPTP = 'pptp',
  L2TP = 'l2tp',
}

export enum VPNStatus {
  RUNNING = 'running',
  STOPPED = 'stopped',
  ERROR = 'error',
  RESTARTING = 'restarting',
}

export enum VPNClientType {
  USER = 'user',
  SITE = 'site',
  SERVICE = 'service',
}

export enum VPNAuthType {
  CERT = 'cert',
  PASSWORD = 'password',
  SSO = 'sso',
  PSK = 'psk',
  PUBLIC_KEY = 'public_key',
}

export enum DNSZoneType {
  MASTER = 'master',
  SLAVE = 'slave',
  FORWARD = 'forward',
  STUB = 'stub',
}

export enum DNSRecordType {
  A = 'A',
  AAAA = 'AAAA',
  CNAME = 'CNAME',
  MX = 'MX',
  NS = 'NS',
  PTR = 'PTR',
  TXT = 'TXT',
  SRV = 'SRV',
  CAA = 'CAA',
  SOA = 'SOA',
  DNSKEY = 'DNSKEY',
  DS = 'DS',
}

export enum DHCPSubnetType {
  V4 = 'v4',
  V6 = 'v6',
}

export enum DHCPLeaseState {
  ACTIVE = 'active',
  EXPIRED = 'expired',
  RELEASED = 'released',
}

export enum DHCPHAMode {
  HOT_STANDBY = 'hot-standby',
  LOAD_BALANCING = 'load-balancing',
}

export interface Instance {
  id: number;
  name: string;
  hostname: string;
  capabilities: string[];
  api_endpoint: string;
  status: InstanceStatus;
  last_seen: string | null;
  config: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface InstanceCreate {
  name: string;
  hostname: string;
  capabilities?: string[];
  api_key?: string;
}

export interface InstanceUpdate {
  name?: string;
  hostname?: string;
  status?: InstanceStatus;
  capabilities?: string[];
  config?: Record<string, unknown>;
}

export interface User {
  id: number;
  username: string;
  email: string;
  auth_backend: AuthBackend;
  role: UserRole;
  is_active: boolean;
  instances: number[];
  preferences: Record<string, unknown>;
  last_login: string | null;
  created_at: string;
  updated_at: string;
}

export interface UserCreate {
  username: string;
  email: string;
  password?: string;
  auth_backend?: AuthBackend;
  role?: UserRole;
  instances?: number[];
}

export interface UserUpdate {
  email?: string;
  role?: UserRole;
  is_active?: boolean;
  instances?: number[];
  preferences?: Record<string, unknown>;
}

export interface UserPasswordChange {
  current_password: string;
  new_password: string;
}

export interface LoginRequest {
  username: string;
  password: string;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export interface FirewallRule {
  id: number;
  instance_id: number;
  name: string;
  description: string | null;
  enabled: boolean;
  source_type: string;
  source_value: string | null;
  dest_type: string;
  dest_value: string | null;
  service_protocol: string;
  service_ports: string | null;
  action: FirewallAction;
  log_enabled: boolean;
  order_index: number;
  created_by: number | null;
  created_at: string;
  updated_at: string;
}

export interface FirewallRuleCreate {
  name: string;
  description?: string;
  enabled?: boolean;
  source_type?: string;
  source_value?: string;
  dest_type?: string;
  dest_value?: string;
  service_protocol?: string;
  service_ports?: string;
  action?: FirewallAction;
  log_enabled?: boolean;
}

export interface FirewallRuleUpdate {
  name?: string;
  description?: string;
  enabled?: boolean;
  source_type?: string;
  source_value?: string;
  dest_type?: string;
  dest_value?: string;
  service_protocol?: string;
  service_ports?: string;
  action?: FirewallAction;
  log_enabled?: boolean;
}

/**
 * GET /firewall/stats/{instanceId} passthrough: agent payload when reachable
 * (nftables/connections{tracked,max}/timestamp), zeroed fallback otherwise.
 * `apply_error` lives only on the agent /firewall/status (no gateway route at
 * HEAD) — optional so it renders once the passthrough follow-up lands.
 */
export interface FirewallStats {
  nftables?: Record<string, unknown>
  connections?: { tracked: number; max: number } | number
  timestamp?: string
  instance_id?: number
  packets_accepted?: number
  packets_dropped?: number
  blacklist_size?: number
  top_blocked_ips?: unknown[]
  apply_error?: string | null
}

/** Mirrors agent /firewall/rollback; gateway route is a REQUIRED follow-up. */
export interface FirewallRollbackResponse {
  restored?: boolean
  mechanism?: string
  restored_from?: string
  restored_artifacts?: string[]
  status?: string
}

/**
 * GET /firewall/status/{instanceId} passthrough: the gateway relays the
 * agent's /firewall/status payload verbatim (validation_mode, table_present,
 * last_applied_at). An unreachable agent yields {"status": "unreachable"}.
 */
export interface FirewallStatus {
  validation_mode?: boolean
  table_present?: boolean
  last_applied_at?: string | null
  apply_error?: string | null
  status?: string
}

export interface NATRule {
  id: number
  instance_id: number
  name: string
  description: string | null
  enabled: boolean
  type: NATType
  interface: string | null
  source_network: string | null
  dest_network: string | null
  to_source: string | null
  to_destination: string | null
  service_protocol: string | null
  service_ports: string | null
  order_index: number
  created_by: number | null
  created_at: string
  updated_at: string
}

export interface NATRuleCreate {
  name: string
  description?: string | null
  enabled?: boolean
  type?: NATType
  interface?: string | null
  source_network?: string | null
  dest_network?: string | null
  to_source?: string | null
  to_destination?: string | null
  service_protocol?: string | null
  service_ports?: string | null
}

export interface InterfaceRoute {
  to: string;
  via?: string | null;
  on_link?: boolean;
}

export interface NetworkInterface {
  id: number;
  instance_id: number;
  name: string;
  type: string;
  config_type: string;
  ip_address: string | null;
  netmask: string | null;
  gateway: string | null;
  mtu: number | null;
  ipv6_address?: string | null;
  ipv6_gateway?: string | null;
  dns_servers?: string[] | null;
  routes?: InterfaceRoute[] | null;
  bandwidth_in: number | null;
  bandwidth_out: number | null;
  description: string | null;
  enabled: boolean;
  updated_at: string;
}

export interface NetworkInterfaceCreate {
  name: string;
  type?: string;
  config_type?: string;
  ip_address?: string | null;
  netmask?: string | null;
  gateway?: string | null;
  mtu?: number | null;
  ipv6_address?: string | null;
  ipv6_gateway?: string | null;
  dns_servers?: string[] | null;
  routes?: InterfaceRoute[] | null;
  bandwidth_in?: number | null;
  bandwidth_out?: number | null;
  description?: string | null;
  enabled?: boolean;
}

export interface NetworkInterfaceUpdate {
  name?: string;
  type?: string;
  config_type?: string;
  ip_address?: string | null;
  netmask?: string | null;
  gateway?: string | null;
  mtu?: number | null;
  ipv6_address?: string | null;
  ipv6_gateway?: string | null;
  dns_servers?: string[] | null;
  routes?: InterfaceRoute[] | null;
  bandwidth_in?: number | null;
  bandwidth_out?: number | null;
  description?: string | null;
  enabled?: boolean;
}

export interface InterfaceLiveState {
  name: string;
  operstate: string;
  up: boolean;
  mtu: number | null;
  mac: string | null;
  addresses: Array<{ address: string; prefixlen: number }>;
  has_default_route: boolean;
}

export interface InterfaceLiveStateResponse {
  interfaces: InterfaceLiveState[];
  default_route_interface: string | null;
  default_gateway: string | null;
}

export interface InterfaceApplyProbe {
  name: string;
  ok: boolean;
  detail?: string;
}

export interface InterfaceApplyResult {
  success: boolean;
  changes: Array<{ interface: string; action: string; detail: string; ok: boolean }>;
  default_route_interface: string | null;
  netplan_file: string | null;
  netplan_written: boolean;
  message: string;
  try_mode?: boolean;
  probes?: InterfaceApplyProbe[];
  netplan_outcome?: 'accepted' | 'reverted' | 'error' | null;
  snapshot_dir?: string | null;
}

export interface InterfaceRefreshResult {
  created: number;
  updated: number;
  interfaces: string[];
}

export interface InstanceApiKey {
  instance_id: number;
  api_key: string;
}

export interface MailDomain {
  id: number;
  instance_id: number;
  domain: string;
  enabled: boolean;
  spam_filter_enabled: boolean;
  virus_scan_enabled: boolean;
  dkim_enabled: boolean;
  dmarc_enabled: boolean;
  spf_enabled: boolean;
  llm_enabled: boolean;
  llm_config: Record<string, unknown>;
  groupware_enabled: boolean;
  mta_forward_enabled: boolean;
  mta_forward_host?: string | null;
  mta_forward_port?: number;
  created_at: string;
  updated_at: string;
}

export interface MailDomainCreate {
  domain: string;
  enabled?: boolean;
  spam_filter_enabled?: boolean;
  virus_scan_enabled?: boolean;
  dkim_enabled?: boolean;
  dmarc_enabled?: boolean;
  spf_enabled?: boolean;
  llm_enabled?: boolean;
  llm_config?: Record<string, unknown>;
  groupware_enabled?: boolean;
  mta_forward_enabled?: boolean;
  mta_forward_host?: string | null;
  mta_forward_port?: number;
}

export interface MailDomainUpdate {
  enabled?: boolean;
  spam_filter_enabled?: boolean;
  virus_scan_enabled?: boolean;
  dkim_enabled?: boolean;
  dmarc_enabled?: boolean;
  spf_enabled?: boolean;
  llm_enabled?: boolean;
  llm_config?: Record<string, unknown>;
  groupware_enabled?: boolean;
  mta_forward_enabled?: boolean;
  mta_forward_host?: string | null;
  mta_forward_port?: number;
}

export type MailDnsCheckStatus = 'correct' | 'incorrect' | 'missing' | 'error';

export interface MailDnsRecordSpec {
  key: string;
  type: string;
  name: string;
  value: string | null;
  note?: string | null;
}

export interface MailDnsRecordsResponse {
  domain: string;
  records: MailDnsRecordSpec[];
}

export interface MailDnsCheckItem {
  key: string;
  type: string;
  name: string;
  expected_value: string | null;
  found_values: string[];
  status: MailDnsCheckStatus;
  detail?: string | null;
}

export interface MailDnsCheckResponse {
  checked_at: string;
  results: MailDnsCheckItem[];
}

export interface MailUser {
  id: number;
  domain_id: number;
  username: string;
  full_name: string | null;
  quota_bytes: number;
  quota_used: number;
  enabled: boolean;
  forward_to: string[];
  vacation_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface MailUserCreate {
  username: string;
  full_name?: string;
  password?: string;
  quota_bytes?: number;
  enabled?: boolean;
  forward_to?: string[];
}

export interface MailUserUpdate {
  full_name?: string;
  password?: string;
  quota_bytes?: number;
  enabled?: boolean;
  forward_to?: string[];
  vacation_enabled?: boolean;
  vacation_message?: string;
}

export interface MailAlias {
  id: number;
  domain_id: number;
  source: string;
  destination: string;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface MailAliasCreate {
  source: string;
  destination: string;
  enabled?: boolean;
}

export interface MailAliasUpdate {
  source?: string;
  destination?: string;
  enabled?: boolean;
}

export interface CategoryConfig {
  name: string;
  color: string;
  default_action: string;
}

export interface MailMessage {
  id: number;
  domain_id: number;
  message_id: string;
  sender: string;
  recipients: string[];
  subject: string | null;
  size_bytes: number | null;
  body_preview: string | null;
  spam_score: number | null;
  virus_status: string | null;
  llm_category: string | null;
  llm_confidence: number | null;
  llm_reason: string | null;
  llm_provider: string | null;
  llm_model: string | null;
  classified_at: string | null;
  action_taken: string;
  action_reason: string | null;
  action_taken_at: string | null;
  action_taken_by: number | null;
  status: string;
  received_at: string;
}

/** One page of exim mainlog lines from a mail agent. `next_offset: null` = end of data. */
export interface MailLogsPage {
  lines: string[];
  total_matched: number;
  next_offset: number | null;
}

/** Server-side AND-combined mainlog filters. since/until are naive "YYYY-MM-DD HH:MM" in agent-local time. */
export interface MailLogsFilters {
  q?: string;
  domain?: string;
  mail_id?: string;
  since?: string;
  until?: string;
}

export type VPNTunnelType = 'server' | 'client' | 'site-to-site'

export interface VPNServer {
  id: number;
  instance_id: number;
  name: string;
  description: string | null;
  enabled: boolean;
  protocol: VPNProtocol;
  listen_address: string;
  listen_port: number | null;
  network_cidr: string;
  ipv6_tunnel_network?: string;
  dns_servers: string[];
  push_routes: string[];
  internet_redirect: boolean;
  status: VPNStatus;
  started_at?: string | null;
  config: Record<string, unknown>;
  connected_clients: number;
  bytes_received: number;
  bytes_sent: number;
  created_by: number | null;
  created_at: string;
  updated_at: string;
  // Outgoing tunnel fields (client / site-to-site mode, todo 23)
  tunnel_type?: VPNTunnelType | null;
  endpoint?: string | null;
  peer_public_key?: string | null;
  allowed_ips?: string | null;
  persistent_keepalive?: number | null;
  local_address?: string | null;
}

/** Admin-only create/update shape — the only variant that carries the site-to-site tunnel private_key. */
export interface VPNServerAdmin extends VPNServer {
  private_key?: string | null;
}

export interface VPNServerCreate {
  name: string;
  description?: string;
  enabled?: boolean;
  protocol: VPNProtocol;
  listen_address?: string;
  listen_port?: number;
  network_cidr?: string;
  ipv6_tunnel_network?: string;
  dns_servers?: string[];
  push_routes?: string[];
  internet_redirect?: boolean;
  wireguard_config?: WireGuardConfig;
  ipsec_config?: IPSecConfig;
  openvpn_config?: OpenVPNConfig;
  l2tp_config?: L2TPConfig;
  pptp_config?: PPTPConfig;
}

export interface VPNServerUpdate {
  name?: string;
  description?: string;
  enabled?: boolean;
  listen_address?: string;
  listen_port?: number;
  network_cidr?: string;
  ipv6_tunnel_network?: string;
  dns_servers?: string[];
  push_routes?: string[];
  internet_redirect?: boolean;
  config?: Record<string, unknown>;
  tunnel_type?: VPNTunnelType;
  endpoint?: string | null;
  peer_public_key?: string | null;
  allowed_ips?: string | null;
  persistent_keepalive?: number | null;
  local_address?: string | null;
}

export interface WireGuardConfig {
  private_key?: string;
  public_key?: string;
  listen_port?: number;
  network_cidr?: string;
  ipv6_tunnel_network?: string;
  ipv6_nat_enabled?: boolean;
  post_up?: string;
  post_down?: string;
  mtu?: number;
}

export interface IPSecConfig {
  tunnel_type?: string;
  ike_encryption?: string;
  ike_integrity?: string;
  ike_dh_group?: string;
  ike_lifetime?: number;
  esp_encryption?: string;
  esp_integrity?: string;
  esp_dh_group?: string;
  esp_lifetime?: number;
  auth_method?: string;
  dpd_enabled?: boolean;
  dpd_interval?: number;
  dpd_timeout?: number;
  mobike?: boolean;
}

export interface OpenVPNConfig {
  mode?: string;
  topology?: string;
  cipher?: string;
  auth_digest?: string;
  tls_version_min?: string;
  tls_cipher?: string;
  protocol?: string;
  port?: number;
  compression?: string | null;
  fast_io?: boolean;
  duplicate_cn?: boolean;
  client_to_client?: boolean;
  max_clients?: number;
  keepalive_interval?: number;
  keepalive_timeout?: number;
}

export interface L2TPConfig {
  ppp_interface?: string;
  ppp_options?: string[];
  ipsec_psk?: string;
  chap_secrets?: boolean;
  ms_dns?: string[];
}

export interface PPTPConfig {
  ppp_interface?: string;
  require_mppe?: boolean;
  ms_dns?: string[];
}

export interface VPNClient {
  id: number;
  server_id: number;
  user_id: number | null;
  name: string;
  description: string | null;
  enabled: boolean;
  client_type: VPNClientType;
  auth_type: VPNAuthType;
  assigned_ip: string | null;
  allowed_ips: string[];
  push_routes_override: string[];
  last_connected: string | null;
  last_ip: string | null;
  connection_count: number;
  bytes_received: number;
  bytes_sent: number;
  public_key: string | null;
  // Admin-only (create/regenerate responses) — list/detail never include these;
  // they embed the raw WireGuard private key, so non-admin data must not carry them.
  config_qr?: string | null;
  config_file?: string | null;
  created_at: string;
  updated_at: string;
}

/** Admin-only create response shape — the only variant that carries the generated config. */
export interface VPNClientAdmin extends VPNClient {
  config_qr: string | null;
  config_file: string | null;
}

/** Client configuration payload returned by the admin-only download endpoint. */
export interface VPNClientConfig {
  client_id: number;
  server_name: string;
  protocol: VPNProtocol;
  config_format: string;
  config_data: string; // Base64 encoded
  filename: string;
}

export interface VPNClientCreate {
  name: string;
  description?: string;
  enabled?: boolean;
  client_type?: VPNClientType;
  auth_type?: VPNAuthType;
  assigned_ip?: string;
  allowed_ips?: string[];
  push_routes_override?: string[];
  user_id?: number;
  generate_qr?: boolean;
}

export interface VPNClientUpdate {
  name?: string;
  description?: string;
  enabled?: boolean;
  assigned_ip?: string;
  allowed_ips?: string[];
  push_routes_override?: string[];
}

export interface VPNConnection {
  id: number;
  server_id: number;
  client_id: number;
  client_name: string;
  protocol: VPNProtocol;
  client_ip: string;
  virtual_ip: string;
  connected_at: string;
  bytes_received: number;
  bytes_sent: number;
  status: string;
}

export interface VPNProtocolRecommendation {
  protocol: VPNProtocol;
  priority: number;
  security_score: number;
  performance_score: number;
  compatibility_score: number;
  description: string;
  use_cases: string[];
}

export interface VPNSiteToSiteLive {
  up: boolean | null;
  interface: string | null;
  address: string | null;
  endpoint: string | null;
  latest_handshake_sec: number | null;
  transfer_rx: number | null;
  transfer_tx: number | null;
}

export interface VPNSiteToSiteStatus {
  server_id: number;
  name: string;
  status: string;
  protocol: string;
  remote_endpoint: string | null;
  allowed_ips: string | null;
  persistent_keepalive: number | null;
  local_address: string | null;
  agent: 'online' | 'offline';
  live: VPNSiteToSiteLive | null;
}

export interface VPNSiteToSiteInitialize {
  endpoint: string;
  peer_public_key: string;
  allowed_ips?: string;
  local_address?: string;
  persistent_keepalive?: number;
}

export interface VPNSiteToSiteInitializeResponse {
  status: string;
  server_id: number;
  agent?: unknown;
  message: string;
}

export interface VPNRegenerateResponse {
  status: string;
  message: string;
  public_key: string;
}

export interface DNSServer {
  id: number;
  instance_id: number;
  name: string;
  description: string | null;
  enabled: boolean;
  status: string;
  listening_addresses: string[];
  port: number;
  is_recursive: boolean;
  is_authoritative: boolean;
  forwarders: string[];
  allow_query: string[];
  allow_transfer: string[];
  also_notify: string[];
  dnssec_enabled: boolean;
  created_by: number | null;
  created_at: string;
  updated_at: string;
  zones_count: number;
}

export interface DNSServerCreate {
  name: string;
  description?: string;
  enabled?: boolean;
  listening_addresses?: string[];
  port?: number;
  is_recursive?: boolean;
  is_authoritative?: boolean;
  forwarders?: string[];
  allow_query?: string[];
  allow_transfer?: string[];
  also_notify?: string[];
  dnssec_enabled?: boolean;
}

export interface DNSServerUpdate {
  name?: string;
  description?: string;
  enabled?: boolean;
  listening_addresses?: string[];
  port?: number;
  is_recursive?: boolean;
  is_authoritative?: boolean;
  forwarders?: string[];
  allow_query?: string[];
  allow_transfer?: string[];
  also_notify?: string[];
  dnssec_enabled?: boolean;
}

export interface DNSZone {
  id: number;
  server_id: number;
  name: string;
  description: string | null;
  zone_type: DNSZoneType;
  is_reverse: boolean;
  reverse_network: string | null;
  serial: number;
  refresh: number;
  retry: number;
  expire: number;
  minimum_ttl: number;
  enabled: boolean;
  master_server_address: string | null;
  forwarders: string[];
  dnssec_enabled: boolean;
  dnssec_algorithm: string;
  dnssec_ds_record: string | null;
  created_by: number | null;
  created_at: string;
  updated_at: string;
  records_count: number;
}

export interface DNSZoneCreate {
  name: string;
  description?: string;
  zone_type: DNSZoneType;
  is_reverse?: boolean;
  reverse_network?: string;
  refresh?: number;
  retry?: number;
  expire?: number;
  minimum_ttl?: number;
  enabled?: boolean;
  dnssec_enabled?: boolean;
}

export interface DNSRecord {
  id: number;
  zone_id: number;
  name: string;
  record_type: DNSRecordType;
  content: string;
  ttl: number;
  priority: number;
  weight: number;
  port: number;
  flags: string;
  tag: string | null;
  comment: string | null;
  is_system: boolean;
  created_by: number | null;
  created_at: string;
  updated_at: string;
}

export interface DNSRecordCreate {
  name: string;
  record_type: DNSRecordType;
  content: string;
  ttl?: number;
  priority?: number;
  weight?: number;
  port?: number;
  flags?: string;
  tag?: string;
  comment?: string;
}

export interface DNSRecordUpdate {
  name?: string;
  record_type?: DNSRecordType;
  content?: string;
  ttl?: number;
}

export interface DHCPServer {
  id: number;
  instance_id: number;
  name: string;
  description: string | null;
  enabled: boolean;
  status: string;
  kea_ctrl_agent_address: string;
  kea_ctrl_agent_port: number;
  ha_enabled: boolean;
  ha_mode: DHCPHAMode;
  ha_peer_address: string | null;
  dhcpv4_enabled: boolean;
  dhcpv6_enabled: boolean;
  created_by: number | null;
  created_at: string;
  updated_at: string;
  subnets_count: number;
}

export interface DHCPServerCreate {
  name: string;
  description?: string;
  enabled?: boolean;
  kea_ctrl_agent_address?: string;
  kea_ctrl_agent_port?: number;
  ha_enabled?: boolean;
  ha_mode?: DHCPHAMode;
  ha_peer_address?: string;
  dhcpv4_enabled?: boolean;
  dhcpv6_enabled?: boolean;
}

export interface DHCPSubnet {
  id: number;
  server_id: number;
  name: string;
  description: string | null;
  subnet: string;
  type: DHCPSubnetType;
  interface: string | null;
  relay_addresses: string[];
  domain_name: string | null;
  dns_servers: string[];
  ntp_servers: string[];
  routers: string[];
  lease_time_default: number;
  lease_time_max: number;
  lease_time_min: number;
  delegated_prefix_length: number | null;
  enabled: boolean;
  created_at: string;
  updated_at: string;
  pools_count: number;
  reservations_count: number;
  leases_count: number;
}

export interface DHCPSubnetCreate {
  name: string;
  description?: string;
  subnet: string;
  type: DHCPSubnetType;
  interface?: string;
  relay_addresses?: string[];
  domain_name?: string;
  dns_servers?: string[];
  ntp_servers?: string[];
  routers?: string[];
  lease_time_default?: number;
  lease_time_max?: number;
  lease_time_min?: number;
  delegated_prefix_length?: number;
  enabled?: boolean;
}

export interface DHCPPool {
  id: number;
  subnet_id: number;
  start_address: string;
  end_address: string;
  type: DHCPSubnetType;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface DHCPPoolCreate {
  start_address: string;
  end_address: string;
  type: DHCPSubnetType;
  enabled?: boolean;
}

export interface DHCPReservation {
  id: number;
  subnet_id: number;
  hostname: string | null;
  ip_address: string;
  hw_address: string;
  type: DHCPSubnetType;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface DHCPReservationCreate {
  hostname?: string;
  ip_address: string;
  hw_address: string;
  type: DHCPSubnetType;
  description?: string;
}

export interface DHCPOption {
  id: number;
  subnet_id: number;
  option_code: number;
  option_name: string;
  option_value: string;
  type: DHCPSubnetType;
  created_at: string;
  updated_at: string;
}

export interface DHCPOptionCreate {
  option_code: number;
  option_name: string;
  option_value: string;
  type: DHCPSubnetType;
}

export interface DHCPLease {
  id: number;
  subnet_id: number;
  pool_id: number | null;
  ip_address: string;
  hw_address: string | null;
  hostname: string | null;
  client_id: string | null;
  lease_start: string | null;
  lease_end: string | null;
  released_at: string | null;
  state: DHCPLeaseState;
  created_at: string;
  updated_at: string;
}

export interface DHCPLeaseReleaseResponse {
  id: number;
  state: DHCPLeaseState;
  released_at: string;
}

export interface AuditLog {
  id: number;
  user_id: number | null;
  instance_id: number | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  old_value: Record<string, unknown> | null;
  new_value: Record<string, unknown> | null;
  ip_address: string | null;
  timestamp: string;
}

export interface LLMConfig {
  provider: string;
  model: string;
  api_key?: string;
  api_base?: string;
  temperature: number;
  max_tokens: number;
  system_prompt: string;
  auto_classify: boolean;
  confidence_threshold: number;
  categories: string[];
}

export interface LLMProvider {
  id: number;
  name: string;
  provider_type: 'openai' | 'anthropic' | 'ollama' | 'custom';
  base_url: string | null;
  api_key: string | null;
  is_enabled: boolean;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface LLMProviderCreate {
  name: string;
  provider_type: 'openai' | 'anthropic' | 'ollama' | 'custom';
  base_url?: string | null;
  api_key?: string | null;
  is_enabled?: boolean;
  is_default?: boolean;
}

export interface LLMProviderUpdate {
  name?: string;
  provider_type?: 'openai' | 'anthropic' | 'ollama' | 'custom';
  base_url?: string | null;
  api_key?: string | null;
  is_enabled?: boolean;
  is_default?: boolean;
}

export interface LLMModel {
  id: number;
  provider_id: number;
  name: string;
  display_name: string | null;
  description: string | null;
  max_tokens: number | null;
  supports_vision: boolean;
  is_enabled: boolean;
  created_at: string;
}

export interface LLMModelCreate {
  provider_id: number;
  name: string;
  display_name?: string | null;
  description?: string | null;
  max_tokens?: number | null;
  supports_vision?: boolean;
  is_enabled?: boolean;
}

export interface LLMModelUpdate {
  name?: string;
  display_name?: string | null;
  description?: string | null;
  max_tokens?: number | null;
  supports_vision?: boolean;
  is_enabled?: boolean;
}

export interface LLMUseCaseConfig {
  id: number;
  use_case: 'email_classification' | 'assistant_chat' | 'security_audit';
  provider_id: number | null;
  model_id: number | null;
  temperature: number;
  max_tokens: number;
  top_p: number;
  system_prompt: string | null;
  timeout_seconds: number;
  is_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface LLMModelDiscovery {
  id: string;
  display_name?: string | null;
  size?: number | null;
  owned_by?: string | null;
}

export interface LLMModelDiscoveryResponse {
  provider_id: number;
  provider_type: 'openai' | 'anthropic' | 'ollama' | 'custom';
  models: LLMModelDiscovery[];
}

export interface LLMModelSyncResponse {
  provider_id: number;
  discovered: number;
  created: number;
}

export interface LLMUseCaseConfigUpdate {
  use_case?: 'email_classification' | 'assistant_chat' | 'security_audit';
  provider_id?: number | null;
  model_id?: number | null;
  temperature?: number;
  max_tokens?: number;
  top_p?: number;
  system_prompt?: string | null;
  timeout_seconds?: number;
  is_enabled?: boolean;
}

export interface LDAPConfig {
  server_url: string;
  bind_dn: string;
  bind_password: string;
  base_dn: string;
  user_filter: string;
  group_filter?: string;
}

export interface AssistantMessage {
  role: 'user' | 'assistant';
  content: string;
}

export interface AssistantResponse {
  response: string;
  type?: string;
  data?: Record<string, unknown>;
  suggestions?: string[];
}

export interface SimulationRequest {
  rules: FirewallRule[];
  packet: {
    src_ip: string;
    dst_ip: string;
    protocol: string;
    src_port?: number;
    dst_port?: number;
    interface_in?: string;
    interface_out?: string;
    state?: string;
  };
}

export interface SimulationResult {
  action: FirewallAction;
  matched_rule: number | null;
  matched_rule_name: string | null;
  trace: Array<{
    rule_id: number;
    rule_name: string;
    matched: boolean;
    reason: string;
  }>;
}

export interface TestSuiteRequest {
  rules: FirewallRule[];
  test_cases: Array<{
    name: string;
    packet: SimulationRequest['packet'];
    expected_action: FirewallAction;
  }>;
}

export interface TestSuiteResult {
  total: number;
  passed: number;
  failed: number;
  results: Array<{
    name: string;
    passed: boolean;
    expected: FirewallAction;
    actual: FirewallAction;
    details: string;
  }>;
}

export interface ApiError {
  detail: string;
}

// Routing Types
export interface RoutingRule {
  id: number;
  instance_id: number;
  name: string;
  enabled: boolean;
  source_network?: string;
  dest_network?: string;
  service?: string;
  inbound_interface?: string;
  gateway?: string;
  outbound_interface?: string;
  mark?: number;
  order_index: number;
  created_at: string;
  updated_at: string;
}

export interface RoutingRuleCreate {
  name: string;
  enabled?: boolean;
  source_network?: string;
  dest_network?: string;
  service?: string;
  inbound_interface?: string;
  gateway?: string;
  outbound_interface?: string;
  mark?: number;
  order_index?: number;
}

export interface RoutingRuleUpdate {
  name?: string;
  enabled?: boolean;
  source_network?: string;
  dest_network?: string;
  service?: string;
  inbound_interface?: string;
  gateway?: string;
  outbound_interface?: string;
  mark?: number;
  order_index?: number;
}

export interface QoSClass {
  id: number
  policy_id: number
  name: string
  priority: number
  min_rate_kbps: number
  max_rate_kbps: number
  match_ports: number[]
  match_dscp: string | null
  match_protocol: string
  created_at: string
  updated_at: string
}

export interface QoSPolicy {
  id: number
  instance_id: number
  name: string
  description: string | null
  enabled: boolean
  interface_name: string
  interface_id: number | null
  algorithm: 'cake' | 'fq_codel' | 'htb'
  download_kbps: number
  upload_kbps: number
  applied: boolean
  last_applied_at: string | null
  apply_error: string | null
  classes: QoSClass[]
  created_by: number | null
  created_at: string
  updated_at: string
}

export interface QoSQueueStats {
  qdisc: string
  sent_bytes: number
  sent_pkts: number
  dropped_pkts: number
  overlimits: number
  backlog_bytes: number
  backlog_pkts: number
}

export interface QoSStats {
  policy_id: number
  interface: string
  algorithm: string
  download_kbps: number
  upload_kbps: number
  queues: QoSQueueStats[]
  raw: Record<string, any> | null
  collected_at: string
}

export interface QoSPolicyCreate {
  name: string
  description?: string
  enabled?: boolean
  interface_name: string
  interface_id?: number | null
  algorithm: 'cake' | 'fq_codel' | 'htb'
  download_kbps: number
  upload_kbps: number
  classes?: {
    name: string
    priority: number
    min_rate_kbps: number
    max_rate_kbps: number
    match_ports?: number[]
    match_dscp?: string | null
    match_protocol?: string
  }[]
}

export interface QoSPolicyUpdate {
  name?: string
  description?: string
  enabled?: boolean
  algorithm?: 'cake' | 'fq_codel' | 'htb'
  download_kbps?: number
  upload_kbps?: number
}

// Metrics Types
export interface MetricSnapshot {
  id: number;
  instance_id: number;
  timestamp: string;
  cpu_percent?: number;
  memory_percent?: number;
  memory_used_bytes?: number;
  memory_total_bytes?: number;
  disk_percent?: number;
  disk_used_bytes?: number;
  disk_total_bytes?: number;
  interface_stats?: Array<{
    name: string;
    rx_bytes?: number;
    tx_bytes?: number;
  }>;
  mail_queue_size?: number;
  mail_inbound_count?: number;
  mail_outbound_count?: number;
  mail_spam_count?: number;
  mail_virus_count?: number;
}

export interface MetricsQuery {
  instance_ids?: number[];
  start_time?: string;
  end_time?: string;
  granularity?: string;
}

export interface MetricsSummary {
  instance_id: number;
  cpu_avg: number;
  cpu_max: number;
  memory_avg: number;
  memory_max: number;
  disk_avg: number;
  disk_max: number;
  network_in_total: number;
  network_out_total: number;
  mail_total_inbound: number;
  mail_total_outbound: number;
  period_start: string;
  period_end: string;
}

export interface DashboardData {
  instance_id: number;
  firewall_rule_count: number;
  mail_domain_count: number;
  vpn_server_count: number;
  system: {
    cpu_percent?: number;
    memory_percent?: number;
    memory_used_bytes?: number;
    memory_total_bytes?: number;
    disk_percent?: number;
    disk_used_bytes?: number;
    disk_total_bytes?: number;
  };
  network: {
    interfaces?: Array<{
      name: string;
      rx_bytes?: number;
      tx_bytes?: number;
    }>;
  };
  mail: {
    queue_size?: number;
    inbound_count?: number;
    outbound_count?: number;
    spam_count?: number;
    virus_count?: number;
    total_received?: number | null;
    total_delivered?: number | null;
    total_spam?: number | null;
    total_virus?: number | null;
    totals_available?: boolean;
  };
}
