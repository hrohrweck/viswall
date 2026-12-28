import {
  useQuery,
  useMutation,
  useInfiniteQuery,
  useQueryClient,
  UseQueryOptions,
} from '@tanstack/react-query'
import { api } from '../utils/api'
import type {
  Instance,
  InstanceCreate,
  InstanceUpdate,
  User,
  UserCreate,
  UserUpdate,
  UserPasswordChange,
  LoginRequest,
  LoginResponse,
  FirewallRule,
  FirewallRuleCreate,
  FirewallRuleUpdate,
  FirewallStats,
  FirewallStatus,
  FirewallRollbackResponse,
  NetworkInterface,
  MailDomain,
  MailDomainCreate,
  MailDomainUpdate,
  MailUser,
  MailUserCreate,
  MailUserUpdate,
  MailAlias,
  MailAliasCreate,
  MailAliasUpdate,
  VPNServer,
  VPNServerCreate,
  VPNServerUpdate,
  VPNServerAdmin,
  VPNClient,
  VPNClientCreate,
  VPNClientUpdate,
  VPNClientAdmin,
  VPNClientConfig,
  VPNProtocolRecommendation,
  VPNSiteToSiteStatus,
  VPNSiteToSiteInitialize,
  VPNSiteToSiteInitializeResponse,
  VPNRegenerateResponse,
  DNSServer,
  DNSServerCreate,
  DNSServerUpdate,
  DNSZone,
  DNSZoneCreate,
  DNSRecord,
  DNSRecordCreate,
  DNSRecordUpdate,
  DHCPServer,
  DHCPServerCreate,
  DHCPSubnet,
  DHCPSubnetCreate,
  DHCPPool,
  DHCPPoolCreate,
  DHCPReservation,
  DHCPReservationCreate,
  DHCPOption,
  DHCPOptionCreate,
  DHCPLease,
  DHCPLeaseReleaseResponse,
  SimulationRequest,
  SimulationResult,
  TestSuiteRequest,
  TestSuiteResult,
  AssistantMessage,
  AssistantResponse,
  AuditLog,
  MetricSnapshot,
  MetricsQuery,
  MetricsSummary,
  DashboardData,
  NetworkInterfaceCreate,
  NetworkInterfaceUpdate,
  InterfaceLiveStateResponse,
  InterfaceApplyResult,
  InterfaceRefreshResult,
  InstanceApiKey,
  RoutingRule,
  RoutingRuleCreate,
  RoutingRuleUpdate,
  LLMConfig,
  LLMProvider,
  LLMProviderCreate,
  LLMProviderUpdate,
  LLMModel,
  LLMModelCreate,
  LLMModelUpdate,
  LLMModelDiscoveryResponse,
  LLMModelSyncResponse,
  LLMUseCaseConfig,
  LLMUseCaseConfigUpdate,
  LDAPConfig,
  QoSPolicy,
  QoSPolicyCreate,
  QoSPolicyUpdate,
  QoSClass,
  QoSStats,
  NATRule,
  NATRuleCreate,
  MailDnsRecordsResponse,
  MailDnsCheckResponse,
  MailMessage,
  MailLogsPage,
  MailLogsFilters,
  CategoryConfig,
} from '../types'

const queryKeys = {
  instances: ['instances'] as const,
  instance: (id: number) => ['instances', id] as const,
  users: ['users'] as const,
  user: (id: number) => ['users', id] as const,
  firewallRules: (instanceId: number) => ['firewall-rules', instanceId] as const,
  firewallStats: (instanceId: number) => ['firewall-stats', instanceId] as const,
  firewallStatus: (instanceId: number) => ['firewall-status', instanceId] as const,
  networkInterfaces: (instanceId: number) => ['network-interfaces', instanceId] as const,
  networkInterfacesLive: (instanceId: number) => ['network-interfaces-live', instanceId] as const,
  mailDomains: (instanceId: number) => ['mail-domains', instanceId] as const,
  mailDomain: (instanceId: number, domainId: number) => ['mail-domains', instanceId, domainId] as const,
  mailDnsRecords: (domainId: number) => ['mail-dns-records', domainId] as const,
  groupwareStatus: (domainId: number) => ['groupware-status', domainId] as const,
  groupwareStats: (domainId: number) => ['groupware-stats', domainId] as const,
  mailUsers: (instanceId: number, domainId: number) => ['mail-users', instanceId, domainId] as const,
  mailAliases: (instanceId: number, domainId: number) => ['mail-aliases', instanceId, domainId] as const,
  mailMessages: (domainId: number, filters?: Record<string, unknown>) => ['mail-messages', domainId, filters] as const,
  mailMessage: (messageId: number) => ['mail-message', messageId] as const,
  mailLogs: (instanceId: number, filters: MailLogsFilters) => ['mail-logs', instanceId, filters] as const,
  vpnServers: (instanceId: number) => ['vpn-servers', instanceId] as const,
  vpnServer: (instanceId: number, serverId: number) => ['vpn-servers', instanceId, serverId] as const,
  vpnClients: (instanceId: number, serverId: number) => ['vpn-clients', instanceId, serverId] as const,
  vpnSiteToSite: (instanceId: number) => ['vpn-site-to-site', instanceId] as const,
  vpnProtocols: ['vpn-protocols'] as const,
  auditLogs: (params?: Record<string, unknown>) => ['audit-logs', params] as const,
  metricsLatest: (instanceId: number) => ['metrics', 'latest', instanceId] as const,
  metricsQuery: (params?: Record<string, unknown>) => ['metrics', 'query', params] as const,
  metricsSummary: (params?: Record<string, unknown>) => ['metrics', 'summary', params] as const,
  dashboardData: (instanceId: number) => ['dashboard', instanceId] as const,
  metricsOverview: ['metrics', 'overview'] as const,
  routingRules: (instanceId: number) => ['routing-rules', instanceId] as const,
  natRules: (instanceId: number) => ['nat-rules', instanceId] as const,
  qosPolicies: (instanceId: number) => ['qos-policies', instanceId] as const,
  qosPolicy: (instanceId: number, policyId: number) => ['qos-policies', instanceId, policyId] as const,
  qosStats: (instanceId: number, policyId: number) => ['qos-stats', instanceId, policyId] as const,
  dnsServers: (instanceId: number) => ['dns-servers', instanceId] as const,
  dnsZones: (serverId: number) => ['dns-zones', serverId] as const,
  dnsRecords: (zoneId: number) => ['dns-records', zoneId] as const,
  dhcpServers: (instanceId: number) => ['dhcp-servers', instanceId] as const,
  dhcpSubnets: (serverId: number) => ['dhcp-subnets', serverId] as const,
  dhcpPools: (subnetId: number) => ['dhcp-pools', subnetId] as const,
  dhcpReservations: (subnetId: number) => ['dhcp-reservations', subnetId] as const,
  dhcpOptions: (subnetId: number) => ['dhcp-options', subnetId] as const,
  dhcpLeases: (subnetId: number) => ['dhcp-leases', subnetId] as const,
  dhcpLeasesActive: (instanceId?: number) =>
    instanceId ? (['dhcp-leases', 'active', instanceId] as const) : (['dhcp-leases', 'active'] as const),
  llmProviders: ['llm-providers'] as const,
  llmProvider: (id: number) => ['llm-providers', id] as const,
  llmModels: (providerId?: number) => ['llm-models', providerId] as const,
  llmModel: (id: number) => ['llm-models', id] as const,
  llmUseCaseConfigs: ['llm-use-case-configs'] as const,
}

export { queryKeys }

export function useInstances(options?: Partial<UseQueryOptions<Instance[]>>) {
  return useQuery<Instance[]>({
    queryKey: queryKeys.instances,
    queryFn: async () => {
      const { data } = await api.get('/instances')
      return data
    },
    ...options,
  })
}

export function useInstance(id: number, options?: Partial<UseQueryOptions<Instance>>) {
  return useQuery<Instance>({
    queryKey: queryKeys.instance(id),
    queryFn: async () => {
      const { data } = await api.get(`/instances/${id}`)
      return data
    },
    enabled: !!id,
    ...options,
  })
}

export function useCreateInstance() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: InstanceCreate) => {
      const { data } = await api.post('/instances', body)
      return data as Instance
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.instances })
    },
  })
}

export function useUpdateInstance() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: InstanceUpdate & { id: number }) => {
      const { data } = await api.patch(`/instances/${id}`, body)
      return data as Instance
    },
    onSuccess: (_, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.instances })
      qc.invalidateQueries({ queryKey: queryKeys.instance(variables.id) })
    },
  })
}

export function useDeleteInstance() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      await api.delete(`/instances/${id}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.instances })
    },
  })
}

export function useUsers() {
  return useQuery<User[]>({
    queryKey: queryKeys.users,
    queryFn: async () => {
      const { data } = await api.get('/users')
      return data
    },
  })
}

export function useUser(id: number) {
  return useQuery<User>({
    queryKey: queryKeys.user(id),
    queryFn: async () => {
      const { data } = await api.get(`/users/${id}`)
      return data
    },
    enabled: !!id,
  })
}

export function useCreateUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: UserCreate) => {
      const { data } = await api.post('/users', body)
      return data as User
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.users })
    },
  })
}

export function useUpdateUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: UserUpdate & { id: number }) => {
      const { data } = await api.patch(`/users/${id}`, body)
      return data as User
    },
    onSuccess: (_, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.users })
      qc.invalidateQueries({ queryKey: queryKeys.user(variables.id) })
    },
  })
}

export function useDeleteUser() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      await api.delete(`/users/${id}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.users })
    },
  })
}

export function useChangePassword() {
  return useMutation({
    mutationFn: async ({ id, ...body }: UserPasswordChange & { id: number }) => {
      await api.post(`/users/${id}/change-password`, body)
    },
  })
}

export function useLogin() {
  return useMutation({
    mutationFn: async (body: LoginRequest) => {
      const { data } = await api.post<LoginResponse>('/auth/login', body)
      return data
    },
  })
}

export function useFirewallRules(instanceId: number, chain?: string) {
  return useQuery<FirewallRule[]>({
    queryKey: [...queryKeys.firewallRules(instanceId), chain],
    queryFn: async () => {
      const params = chain ? { chain } : {}
      const { data } = await api.get(`/firewall/rules/${instanceId}`, { params })
      return data
    },
    enabled: !!instanceId,
  })
}

export function useCreateFirewallRule(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: FirewallRuleCreate) => {
      const { data } = await api.post(`/firewall/rules/${instanceId}`, body)
      return data as FirewallRule
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.firewallRules(instanceId) })
    },
  })
}

export function useUpdateFirewallRule(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    // Rule URLs are rule-scoped: /firewall/rules/{rule_id} (the instance comes
    // from the token) — instanceId stays a hook arg only for invalidation.
    mutationFn: async ({ id, ...body }: FirewallRuleUpdate & { id: number }) => {
      const { data } = await api.patch(`/firewall/rules/${id}`, body)
      return data as FirewallRule
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.firewallRules(instanceId) })
    },
  })
}

export function useDeleteFirewallRule(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (ruleId: number) => {
      await api.delete(`/firewall/rules/${ruleId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.firewallRules(instanceId) })
    },
  })
}

export function useReorderFirewallRule(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ ruleId, direction }: { ruleId: number; direction: 'up' | 'down' }) => {
      await api.post(`/firewall/rules/${ruleId}/move`, null, { params: { direction } })
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.firewallRules(instanceId) })
    },
  })
}

export function useNetworkInterfaces(instanceId: number) {
  return useQuery<NetworkInterface[]>({
    queryKey: queryKeys.networkInterfaces(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/network/interfaces/${instanceId}`)
      return data
    },
    enabled: !!instanceId,
  })
}

export function useLiveNetworkInterfaces(instanceId: number) {
  return useQuery<InterfaceLiveStateResponse>({
    queryKey: queryKeys.networkInterfacesLive(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/network/interfaces/${instanceId}/live`)
      return data
    },
    enabled: false, // fetched on demand via the Discover button
  })
}

export function useCreateNetworkInterface(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (data: NetworkInterfaceCreate) => {
      const { data: created } = await api.post<NetworkInterface>(
        `/network/interfaces/${instanceId}`,
        data,
      )
      return created
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.networkInterfaces(instanceId),
      })
    },
  })
}

export function useUpdateNetworkInterface(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      id,
      ...updates
    }: { id: number } & NetworkInterfaceUpdate) => {
      const { data } = await api.patch<NetworkInterface>(
        `/network/interfaces/detail/${id}`,
        updates,
      )
      return data
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.networkInterfaces(instanceId),
      })
    },
  })
}

export function useDeleteNetworkInterface(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (interfaceId: number) => {
      await api.delete(`/network/interfaces/detail/${interfaceId}`)
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.networkInterfaces(instanceId),
      })
    },
  })
}

export function useApplyNetworkInterfaces(instanceId: number) {
  return useMutation({
    mutationFn: async ({
      force = false,
      try_mode = false,
    }: { force?: boolean; try_mode?: boolean } = {}) => {
      const { data } = await api.post<InterfaceApplyResult>(
        `/network/interfaces/${instanceId}/apply`,
        { force, try_mode },
      )
      return data
    },
  })
}

export function useRefreshNetworkInterfaces(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post<InterfaceRefreshResult>(
        `/network/interfaces/${instanceId}/refresh`,
      )
      return data
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.networkInterfaces(instanceId),
      })
    },
  })
}

export function useRevealInstanceApiKey() {
  return useMutation({
    mutationFn: async (instanceId: number) => {
      const { data } = await api.get<InstanceApiKey>(
        `/instances/${instanceId}/api-key`,
      )
      return data
    },
  })
}

export function useDeployFirewall(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post<{ status: 'ok'; instance_id: number }>(
        `/firewall/apply/${instanceId}`,
      )
      return data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.firewallStats(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.firewallStatus(instanceId) })
    },
  })
}

/** Unreachable when stats are absent or the gateway zeroed fallback (no agent timestamp/nftables). */
export function isFirewallAgentUnreachable(stats: FirewallStats | undefined): boolean {
  return !stats || (typeof stats.timestamp !== 'string' && typeof stats.nftables !== 'object')
}

export function useFirewallStats(
  instanceId: number,
  options?: Partial<UseQueryOptions<FirewallStats>>,
) {
  return useQuery<FirewallStats>({
    queryKey: queryKeys.firewallStats(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/firewall/stats/${instanceId}`)
      return data
    },
    enabled: !!instanceId,
    refetchInterval: (query) =>
      isFirewallAgentUnreachable(query.state.data) ? 120_000 : 30_000,
    ...options,
  })
}

export function useFirewallStatus(
  instanceId: number,
  options?: Partial<UseQueryOptions<FirewallStatus>>,
) {
  return useQuery<FirewallStatus>({
    queryKey: queryKeys.firewallStatus(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/firewall/status/${instanceId}`)
      return data
    },
    enabled: !!instanceId,
    refetchInterval: 30_000,
    ...options,
  })
}

export function useRollbackFirewall(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post(`/firewall/rollback/${instanceId}`)
      return data as FirewallRollbackResponse
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.firewallStats(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.firewallStatus(instanceId) })
    },
  })
}

export function useMailDomains(instanceId: number) {
  return useQuery<MailDomain[]>({
    queryKey: queryKeys.mailDomains(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/mail/domains/${instanceId}`)
      return data
    },
    enabled: !!instanceId,
  })
}

export function useMailDomain(instanceId: number, domainId: number) {
  return useQuery<MailDomain>({
    queryKey: queryKeys.mailDomain(instanceId, domainId),
    queryFn: async () => {
      const { data } = await api.get(`/mail/domains/detail/${domainId}`)
      return data
    },
    enabled: !!instanceId && !!domainId,
  })
}

export function useCreateMailDomain(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: MailDomainCreate) => {
      const { data } = await api.post(`/mail/domains/${instanceId}`, body)
      return data as MailDomain
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailDomains(instanceId) })
    },
  })
}

export function useUpdateMailDomain(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: MailDomainUpdate & { id: number }) => {
      const { data } = await api.patch(`/mail/domains/${id}`, body)
      return data as MailDomain
    },
    onSuccess: (_, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.mailDomains(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.mailDomain(instanceId, variables.id) })
    },
  })
}

export function useDeleteMailDomain(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (domainId: number) => {
      await api.delete(`/mail/domains/${domainId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailDomains(instanceId) })
    },
  })
}

export function useMailDomainDnsRecords(instanceId: number, domainId: number) {
  return useQuery<MailDnsRecordsResponse>({
    queryKey: queryKeys.mailDnsRecords(domainId),
    queryFn: async () => {
      const { data } = await api.get(`/mail/domains/${domainId}/dns-records`)
      return data
    },
    enabled: !!instanceId && !!domainId,
  })
}

export function useMailDnsCheck(instanceId: number, domainId: number) {
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post(`/mail/domains/${domainId}/dns-check`)
      return data as MailDnsCheckResponse
    },
  })
}

export function useGroupwareStatus(domainId: number) {
  return useQuery<{
    domain_id: number
    domain: string
    groupware_enabled: boolean
    sogo_url: string | null
  }>({
    queryKey: queryKeys.groupwareStatus(domainId),
    queryFn: async () => {
      const { data } = await api.get(`/groupware/status/${domainId}`)
      return data
    },
    enabled: !!domainId,
  })
}

export function useEnableGroupware(domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post(`/groupware/enable/${domainId}`)
      return data as MailDomain
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.groupwareStatus(domainId) })
      qc.invalidateQueries({ queryKey: ['mail-domains'] })
    },
  })
}

export function useDisableGroupware(domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post(`/groupware/disable/${domainId}`)
      return data as MailDomain
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.groupwareStatus(domainId) })
      qc.invalidateQueries({ queryKey: ['mail-domains'] })
    },
  })
}

export function useGroupwareStats(domainId: number) {
  return useQuery<Record<string, unknown>>({
    queryKey: queryKeys.groupwareStats(domainId),
    queryFn: async () => {
      const { data } = await api.get(`/groupware/stats/${domainId}`)
      return data
    },
    enabled: !!domainId,
  })
}

export function useMailMessages(domainId: number, filters?: Record<string, unknown>) {
  return useQuery<MailMessage[]>({
    queryKey: queryKeys.mailMessages(domainId, filters),
    queryFn: async () => {
      const { data } = await api.get(`/mail/messages/${domainId}`, { params: filters })
      return data
    },
    enabled: !!domainId,
  })
}

export function useMailMessage(messageId: number) {
  return useQuery<MailMessage>({
    queryKey: queryKeys.mailMessage(messageId),
    queryFn: async () => {
      const { data } = await api.get(`/mail/messages/detail/${messageId}`)
      return data
    },
    enabled: !!messageId,
  })
}

export function useMailLogs(instanceId: number, filters: MailLogsFilters, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: queryKeys.mailLogs(instanceId, filters),
    queryFn: async ({ pageParam }) => {
      // The `.data` destructure is mandatory: utils/api.ts has no
      // response-unwrapping interceptor, so the raw promise resolves to the
      // full AxiosResponse and getNextPageParam would read next_offset off
      // it — always undefined (review blocker B1).
      const { data } = await api.get(`/mail/logs/${instanceId}`, {
        params: { offset: pageParam, limit: 200, ...filters },
      })
      return data as MailLogsPage
    },
    initialPageParam: 0,
    getNextPageParam: (last: MailLogsPage) => last.next_offset ?? undefined,
    enabled,
  })
}

export function useClassifyEmail(domainId: number) {
  return useMutation({
    mutationFn: async (testData: { subject: string; sender: string; body_preview?: string }) => {
      const { data } = await api.post(`/mail/domains/${domainId}/classify`, testData)
      return data as { category: string; confidence: number; reason: string; action: string }
    },
  })
}

export function useReclassifyMessage(messageId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post(`/mail/messages/${messageId}/reclassify`)
      return data as MailMessage
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailMessage(messageId) })
    },
  })
}

export function useMessageAction(messageId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ action, reason }: { action: string; reason?: string }) => {
      const { data } = await api.post(`/mail/messages/${messageId}/action`, { action, reason })
      return data as MailMessage
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailMessage(messageId) })
    },
  })
}

export function useMailUsers(instanceId: number, domainId: number) {
  return useQuery<MailUser[]>({
    queryKey: queryKeys.mailUsers(instanceId, domainId),
    queryFn: async () => {
      const { data } = await api.get(`/mail/users/${domainId}`)
      return data
    },
    enabled: !!instanceId && !!domainId,
  })
}

export function useCreateMailUser(instanceId: number, domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: MailUserCreate) => {
      const { data } = await api.post(`/mail/users/${domainId}`, body)
      return data as MailUser
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailUsers(instanceId, domainId) })
    },
  })
}

export function useUpdateMailUser(instanceId: number, domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: MailUserUpdate & { id: number }) => {
      const { data } = await api.patch(`/mail/users/${id}`, body)
      return data as MailUser
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailUsers(instanceId, domainId) })
    },
  })
}

export function useDeleteMailUser(instanceId: number, domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: number) => {
      await api.delete(`/mail/users/${userId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailUsers(instanceId, domainId) })
    },
  })
}

export function useMailAliases(instanceId: number, domainId: number) {
  return useQuery<MailAlias[]>({
    queryKey: queryKeys.mailAliases(instanceId, domainId),
    queryFn: async () => {
      const { data } = await api.get(`/mail/aliases/${domainId}`)
      return data
    },
    enabled: !!instanceId && !!domainId,
  })
}

export function useCreateMailAlias(instanceId: number, domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: MailAliasCreate) => {
      const { data } = await api.post(`/mail/aliases/${domainId}`, body)
      return data as MailAlias
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailAliases(instanceId, domainId) })
    },
  })
}

export function useUpdateMailAlias(instanceId: number, domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: MailAliasUpdate & { id: number }) => {
      const { data } = await api.patch(`/mail/aliases/${id}`, body)
      return data as MailAlias
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailAliases(instanceId, domainId) })
    },
  })
}

export function useDeleteMailAlias(instanceId: number, domainId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (aliasId: number) => {
      await api.delete(`/mail/aliases/${aliasId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.mailAliases(instanceId, domainId) })
    },
  })
}

export function useRegenerateDkim(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (domainId: number) => {
      const { data } = await api.post(`/mail/domains/${domainId}/dkim/regenerate`)
      return data
    },
    onSuccess: (_, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.mailDomains(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.mailDnsRecords(variables) })
    },
  })
}

export function useVPNServers(instanceId: number) {
  return useQuery<VPNServer[]>({
    queryKey: queryKeys.vpnServers(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/vpn/servers/${instanceId}`)
      return data
    },
    enabled: !!instanceId,
  })
}

export function useVPNServer(instanceId: number, serverId: number) {
  return useQuery<VPNServer>({
    queryKey: queryKeys.vpnServer(instanceId, serverId),
    queryFn: async () => {
      const { data } = await api.get(`/vpn/servers/detail/${serverId}`)
      return data
    },
    enabled: !!instanceId && !!serverId,
  })
}

export function useVPNProtocols() {
  return useQuery<VPNProtocolRecommendation[]>({
    queryKey: queryKeys.vpnProtocols,
    queryFn: async () => {
      const { data } = await api.get('/vpn/protocols/recommendations')
      return data
    },
  })
}

export function useCreateVPNServer(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: VPNServerCreate) => {
      const { data } = await api.post(`/vpn/servers/${instanceId}`, body)
      return data as VPNServerAdmin
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnServers(instanceId) })
    },
  })
}

export function useUpdateVPNServer(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: VPNServerUpdate & { id: number }) => {
      const { data } = await api.patch(`/vpn/servers/${id}`, body)
      return data as VPNServerAdmin
    },
    onSuccess: (_, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnServers(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.vpnServer(instanceId, variables.id) })
      qc.invalidateQueries({ queryKey: queryKeys.vpnSiteToSite(instanceId) })
    },
  })
}

export function useDeleteVPNServer(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (serverId: number) => {
      await api.delete(`/vpn/servers/${serverId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnServers(instanceId) })
    },
  })
}

export function useVPNClients(instanceId: number, serverId: number) {
  return useQuery<VPNClient[]>({
    queryKey: queryKeys.vpnClients(instanceId, serverId),
    queryFn: async () => {
      const { data } = await api.get(`/vpn/servers/${serverId}/clients`)
      return data
    },
    enabled: !!instanceId && !!serverId,
  })
}

export function useCreateVPNClient(instanceId: number, serverId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: VPNClientCreate) => {
      const { data } = await api.post(`/vpn/servers/${serverId}/clients`, body)
      return data as VPNClientAdmin
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnClients(instanceId, serverId) })
    },
  })
}

export function useUpdateVPNClient(instanceId: number, serverId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: VPNClientUpdate & { id: number }) => {
      const { data } = await api.patch(`/vpn/clients/${id}`, body)
      return data as VPNClient
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnClients(instanceId, serverId) })
    },
  })
}

export function useDeleteVPNClient(instanceId: number, serverId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (clientId: number) => {
      await api.delete(`/vpn/clients/${clientId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnClients(instanceId, serverId) })
    },
  })
}

export function useVPNServerAction(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ serverId, action }: { serverId: number; action: 'start' | 'stop' | 'restart' }) => {
      const { data } = await api.post(`/vpn/servers/${serverId}/${action}`)
      return data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnServers(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.vpnSiteToSite(instanceId) })
    },
  })
}

export function useSiteToSiteStatus(instanceId: number) {
  return useQuery<VPNSiteToSiteStatus[]>({
    queryKey: queryKeys.vpnSiteToSite(instanceId),
    queryFn: async () => {
      const { data } = await api.get('/vpn/site-to-site/status', {
        params: { instance_id: instanceId },
      })
      return data
    },
    enabled: !!instanceId,
  })
}

export function useInitializeSiteToSite(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: VPNSiteToSiteInitialize) => {
      const params: Record<string, string | number> = {
        local_instance_id: instanceId,
        remote_endpoint: body.endpoint,
        remote_public_key: body.peer_public_key,
      }
      if (body.allowed_ips) params.allowed_ips = body.allowed_ips
      if (body.local_address) params.local_address = body.local_address
      if (body.persistent_keepalive !== undefined) params.persistent_keepalive = body.persistent_keepalive
      const { data } = await api.post('/vpn/site-to-site/initialize', null, { params })
      return data as VPNSiteToSiteInitializeResponse
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnSiteToSite(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.vpnServers(instanceId) })
    },
  })
}

export function useRegenerateVPNClient(instanceId: number, serverId?: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (clientId: number) => {
      const { data } = await api.post(`/vpn/clients/${clientId}/regenerate`)
      return data as VPNRegenerateResponse
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.vpnServers(instanceId) })
      qc.invalidateQueries({ queryKey: queryKeys.vpnSiteToSite(instanceId) })
      if (serverId) {
        qc.invalidateQueries({ queryKey: queryKeys.vpnClients(instanceId, serverId) })
      }
    },
  })
}

export function useVPNClientConfig() {
  return useMutation({
    mutationFn: async (clientId: number) => {
      const { data } = await api.get<VPNClientConfig>(`/vpn/clients/${clientId}/config`)
      return data
    },
  })
}

export function useSimulatePacket() {
  return useMutation({
    mutationFn: async (body: SimulationRequest) => {
      const { data } = await api.post('/simulation/single', body)
      return data as SimulationResult
    },
  })
}

export function useRunTestSuite() {
  return useMutation({
    mutationFn: async (body: TestSuiteRequest) => {
      const { data } = await api.post('/simulation/test-suite', body)
      return data as TestSuiteResult
    },
  })
}

export function useAssistantChat() {
  return useMutation({
    mutationFn: async (messages: AssistantMessage[]) => {
      const { data } = await api.post('/assistant/chat', { messages })
      return data as AssistantResponse
    },
  })
}

export function useAssistantRuleSuggestion() {
  return useMutation({
    mutationFn: async (description: string) => {
      const { data } = await api.post('/assistant/firewall-rule-suggestion', { description })
      return data as AssistantResponse
    },
  })
}

export function useAuditLogs(params?: Record<string, unknown>) {
  return useQuery<AuditLog[]>({
    queryKey: queryKeys.auditLogs(params),
    queryFn: async () => {
      const { data } = await api.get('/audit', { params })
      return data
    },
  })
}

// Metrics hooks
export function useMetricsLatest(instanceId: number, options?: Partial<UseQueryOptions<MetricSnapshot>>) {
  return useQuery<MetricSnapshot>({
    queryKey: queryKeys.metricsLatest(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/metrics/latest/${instanceId}`)
      return data
    },
    enabled: instanceId > 0,
    ...options,
  })
}

export function useMetricsQuery(params: MetricsQuery, options?: Partial<UseQueryOptions<MetricSnapshot[]>>) {
  return useQuery<MetricSnapshot[]>({
    queryKey: queryKeys.metricsQuery(params as Record<string, unknown>),
    queryFn: async () => {
      const { data } = await api.post('/metrics/query', params)
      return data
    },
    ...options,
  })
}

export function useMetricsSummary(params: MetricsQuery, options?: Partial<UseQueryOptions<MetricsSummary[]>>) {
  return useQuery<MetricsSummary[]>({
    queryKey: queryKeys.metricsSummary(params as Record<string, unknown>),
    queryFn: async () => {
      const { data } = await api.post('/metrics/summary', params)
      return data
    },
    ...options,
  })
}

export function useDashboardData(instanceId: number, options?: Partial<UseQueryOptions<DashboardData>>) {
  return useQuery<DashboardData>({
    queryKey: queryKeys.dashboardData(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/metrics/dashboard/${instanceId}`)
      return data
    },
    enabled: instanceId > 0,
    ...options,
  })
}

export interface MetricsOverview {
  instances: number
  active_instances: number
  firewall_rules: number
  mail_domains: number
  vpn_servers: number
}

export function useMetricsOverview(options?: Partial<UseQueryOptions<MetricsOverview>>) {
  return useQuery<MetricsOverview>({
    queryKey: queryKeys.metricsOverview,
    queryFn: async () => {
      const { data } = await api.get('/metrics/overview')
      return data
    },
    ...options,
  })
}

// Routing hooks
export function useRoutingRules(instanceId: number, options?: Partial<UseQueryOptions<RoutingRule[]>>) {
  return useQuery<RoutingRule[]>({
    queryKey: queryKeys.routingRules(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/routing/rules/${instanceId}`)
      return data
    },
    enabled: instanceId > 0,
    ...options,
  })
}

export function useCreateRoutingRule(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (rule: RoutingRuleCreate) => {
      const { data } = await api.post(`/routing/rules/${instanceId}`, rule)
      return data as RoutingRule
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.routingRules(instanceId) })
    },
  })
}

export function useUpdateRoutingRule(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...rule }: { id: number } & RoutingRuleUpdate) => {
      const { data } = await api.patch(`/routing/rules/${id}`, rule)
      return data as RoutingRule
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.routingRules(instanceId) })
    },
  })
}

export function useDeleteRoutingRule(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      await api.delete(`/routing/rules/${id}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.routingRules(instanceId) })
    },
  })
}

export function useApplyRouting(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const { data } = await api.post(`/routing/apply/${instanceId}`)
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.routingRules(instanceId) })
    },
  })
}

export function useNATRules(instanceId: number) {
  return useQuery<NATRule[]>({
    queryKey: queryKeys.natRules(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/firewall/nat/${instanceId}`)
      return data
    },
    enabled: !!instanceId,
  })
}

export function useCreateNATRule(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: NATRuleCreate) => {
      const { data } = await api.post(`/firewall/nat/${instanceId}`, body)
      return data as NATRule
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.natRules(instanceId) })
    },
  })
}

export function useQoSPolicies(instanceId: number) {
  return useQuery<QoSPolicy[]>({
    queryKey: queryKeys.qosPolicies(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/firewall/qos/${instanceId}`)
      return data
    },
    enabled: !!instanceId,
  })
}

export function useQoSPolicy(instanceId: number, policyId: number) {
  return useQuery<QoSPolicy>({
    queryKey: queryKeys.qosPolicy(instanceId, policyId),
    queryFn: async () => {
      const { data } = await api.get(`/firewall/qos/${instanceId}/${policyId}`)
      return data
    },
    enabled: !!instanceId && !!policyId,
  })
}

export function useCreateQoSPolicy(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: QoSPolicyCreate) => {
      const { data } = await api.post(`/firewall/qos/${instanceId}`, body)
      return data as QoSPolicy
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.qosPolicies(instanceId) })
    },
  })
}

export function useUpdateQoSPolicy(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: QoSPolicyUpdate & { id: number }) => {
      const { data } = await api.patch(`/firewall/qos/${instanceId}/${id}`, body)
      return data as QoSPolicy
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.qosPolicies(instanceId) })
    },
  })
}

export function useDeleteQoSPolicy(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (policyId: number) => {
      await api.delete(`/firewall/qos/${instanceId}/${policyId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.qosPolicies(instanceId) })
    },
  })
}

export function useApplyQoSPolicy(instanceId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (policyId: number) => {
      const { data } = await api.post(`/firewall/qos/${instanceId}/${policyId}/apply`)
      return data as { status: string }
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.qosPolicies(instanceId) })
    },
  })
}

export function useQoSStats(instanceId: number, policyId: number, options?: Partial<UseQueryOptions<QoSStats>>) {
  return useQuery<QoSStats>({
    queryKey: queryKeys.qosStats(instanceId, policyId),
    queryFn: async () => {
      const { data } = await api.get(`/firewall/qos/${instanceId}/${policyId}/stats`)
      return data
    },
    enabled: !!instanceId && !!policyId,
    ...options,
  })
}

export function useCreateQoSClass(instanceId: number, policyId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: Partial<QoSClass>) => {
      const { data } = await api.post(`/firewall/qos/${instanceId}/${policyId}/classes`, body)
      return data as QoSClass
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.qosPolicies(instanceId) })
    },
  })
}

export function useDeleteQoSClass(instanceId: number, policyId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (classId: number) => {
      await api.delete(`/firewall/qos/${instanceId}/${policyId}/classes/${classId}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.qosPolicies(instanceId) })
    },
  })
}

// DNS hooks
export function useDNSServers(instanceId: number) {
  return useQuery<DNSServer[]>({
    queryKey: queryKeys.dnsServers(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/dns/servers/${instanceId}`)
      return data
    },
    enabled: instanceId > 0,
  })
}

export function useCreateDNSServer(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DNSServerCreate) => {
      const { data } = await api.post(`/dns/servers/${instanceId}`, payload)
      return data as DNSServer
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsServers(instanceId) })
    },
  })
}

export function useUpdateDNSServer(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...payload }: DNSServerUpdate & { id: number }) => {
      const { data } = await api.patch(`/dns/servers/${id}`, payload)
      return data as DNSServer
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsServers(instanceId) })
    },
  })
}

export function useDeleteDNSServer(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (serverId: number) => {
      await api.delete(`/dns/servers/${serverId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsServers(instanceId) })
    },
  })
}

export function useDNSServerAction(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ serverId, action }: { serverId: number; action: 'start' | 'stop' | 'reload' }) => {
      const { data } = await api.post(`/dns/servers/${serverId}/actions/${action}`)
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsServers(instanceId) })
    },
  })
}

export function useDNSZones(serverId: number) {
  return useQuery<DNSZone[]>({
    queryKey: queryKeys.dnsZones(serverId),
    queryFn: async () => {
      const { data } = await api.get(`/dns/servers/${serverId}/zones`)
      return data
    },
    enabled: serverId > 0,
  })
}

export function useCreateDNSZone(serverId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DNSZoneCreate) => {
      const { data } = await api.post(`/dns/servers/${serverId}/zones`, payload)
      return data as DNSZone
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsZones(serverId) })
      queryClient.invalidateQueries({ queryKey: ['dns-servers'] })
    },
  })
}

export function useDeleteDNSZone(serverId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (zoneId: number) => {
      await api.delete(`/dns/zones/${zoneId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsZones(serverId) })
      queryClient.invalidateQueries({ queryKey: ['dns-servers'] })
    },
  })
}

export function useDNSRecords(zoneId: number) {
  return useQuery<DNSRecord[]>({
    queryKey: queryKeys.dnsRecords(zoneId),
    queryFn: async () => {
      const { data } = await api.get(`/dns/zones/${zoneId}/records`)
      return data
    },
    enabled: zoneId > 0,
  })
}

export function useCreateDNSRecord(zoneId: number, serverId?: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DNSRecordCreate) => {
      const { data } = await api.post(`/dns/zones/${zoneId}/records`, payload)
      return data as DNSRecord
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsRecords(zoneId) })
      if (serverId !== undefined) {
        queryClient.invalidateQueries({ queryKey: queryKeys.dnsZones(serverId) })
      }
    },
  })
}

export function useDeleteDNSRecord(zoneId: number, serverId?: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (recordId: number) => {
      await api.delete(`/dns/records/${recordId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsRecords(zoneId) })
      if (serverId !== undefined) {
        queryClient.invalidateQueries({ queryKey: queryKeys.dnsZones(serverId) })
      }
    },
  })
}

export function useUpdateDNSRecord(zoneId: number, serverId?: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...payload }: DNSRecordUpdate & { id: number }) => {
      const { data } = await api.patch(`/dns/records/${id}`, payload)
      return data as DNSRecord
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsRecords(zoneId) })
      if (serverId !== undefined) {
        queryClient.invalidateQueries({ queryKey: queryKeys.dnsZones(serverId) })
      }
    },
  })
}

export function useBulkUpdateDNSRecords(zoneId: number, serverId?: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: { record_ids: number[]; changes: DNSRecordUpdate }) => {
      const { data } = await api.patch(`/dns/zones/${zoneId}/records/bulk`, payload)
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsRecords(zoneId) })
      if (serverId !== undefined) {
        queryClient.invalidateQueries({ queryKey: queryKeys.dnsZones(serverId) })
      }
    },
  })
}

export function useBulkDeleteDNSRecords(zoneId: number, serverId?: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (recordIds: number[]) => {
      await api.delete(`/dns/zones/${zoneId}/records/bulk`, { data: { record_ids: recordIds } })
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dnsRecords(zoneId) })
      if (serverId !== undefined) {
        queryClient.invalidateQueries({ queryKey: queryKeys.dnsZones(serverId) })
      }
    },
  })
}

// DHCP hooks
export function useDHCPServers(instanceId: number) {
  return useQuery<DHCPServer[]>({
    queryKey: queryKeys.dhcpServers(instanceId),
    queryFn: async () => {
      const { data } = await api.get(`/dhcp/servers/${instanceId}`)
      return data
    },
    enabled: instanceId > 0,
  })
}

export function useCreateDHCPServer(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DHCPServerCreate) => {
      const { data } = await api.post(`/dhcp/servers/${instanceId}`, payload)
      return data as DHCPServer
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpServers(instanceId) })
    },
  })
}

export function useDeleteDHCPServer(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (serverId: number) => {
      await api.delete(`/dhcp/servers/${serverId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpServers(instanceId) })
    },
  })
}

export function useDHCPServerAction(instanceId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ serverId, action }: { serverId: number; action: 'start' | 'stop' | 'reload' }) => {
      const { data } = await api.post(`/dhcp/servers/${serverId}/actions/${action}`)
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpServers(instanceId) })
    },
  })
}

export function useDHCPSubnets(serverId: number) {
  return useQuery<DHCPSubnet[]>({
    queryKey: queryKeys.dhcpSubnets(serverId),
    queryFn: async () => {
      const { data } = await api.get(`/dhcp/servers/${serverId}/subnets`)
      return data
    },
    enabled: serverId > 0,
  })
}

export function useCreateDHCPSubnet(serverId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DHCPSubnetCreate) => {
      const { data } = await api.post(`/dhcp/servers/${serverId}/subnets`, payload)
      return data as DHCPSubnet
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpSubnets(serverId) })
      queryClient.invalidateQueries({ queryKey: ['dhcp-servers'] })
    },
  })
}

export function useDeleteDHCPSubnet(serverId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (subnetId: number) => {
      await api.delete(`/dhcp/subnets/${subnetId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpSubnets(serverId) })
      queryClient.invalidateQueries({ queryKey: ['dhcp-servers'] })
    },
  })
}

export function useDHCPPools(subnetId: number) {
  return useQuery<DHCPPool[]>({
    queryKey: queryKeys.dhcpPools(subnetId),
    queryFn: async () => {
      const { data } = await api.get(`/dhcp/subnets/${subnetId}/pools`)
      return data
    },
    enabled: subnetId > 0,
  })
}

export function useCreateDHCPPool(subnetId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DHCPPoolCreate) => {
      const { data } = await api.post(`/dhcp/subnets/${subnetId}/pools`, payload)
      return data as DHCPPool
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpPools(subnetId) })
      queryClient.invalidateQueries({ queryKey: ['dhcp-subnets'] })
    },
  })
}

export function useDeleteDHCPPool(subnetId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (poolId: number) => {
      await api.delete(`/dhcp/pools/${poolId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpPools(subnetId) })
      queryClient.invalidateQueries({ queryKey: ['dhcp-subnets'] })
    },
  })
}

export function useDHCPReservations(subnetId: number) {
  return useQuery<DHCPReservation[]>({
    queryKey: queryKeys.dhcpReservations(subnetId),
    queryFn: async () => {
      const { data } = await api.get(`/dhcp/subnets/${subnetId}/reservations`)
      return data
    },
    enabled: subnetId > 0,
  })
}

export function useCreateDHCPReservation(subnetId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DHCPReservationCreate) => {
      const { data } = await api.post(`/dhcp/subnets/${subnetId}/reservations`, payload)
      return data as DHCPReservation
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpReservations(subnetId) })
      queryClient.invalidateQueries({ queryKey: ['dhcp-subnets'] })
    },
  })
}

export function useDeleteDHCPReservation(subnetId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (reservationId: number) => {
      await api.delete(`/dhcp/reservations/${reservationId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpReservations(subnetId) })
      queryClient.invalidateQueries({ queryKey: ['dhcp-subnets'] })
    },
  })
}

export function useDHCPOptions(subnetId: number) {
  return useQuery<DHCPOption[]>({
    queryKey: queryKeys.dhcpOptions(subnetId),
    queryFn: async () => {
      const { data } = await api.get(`/dhcp/subnets/${subnetId}/options`)
      return data
    },
    enabled: subnetId > 0,
  })
}

export function useCreateDHCPOption(subnetId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DHCPOptionCreate) => {
      const { data } = await api.post(`/dhcp/subnets/${subnetId}/options`, payload)
      return data as DHCPOption
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpOptions(subnetId) })
    },
  })
}

export function useDeleteDHCPOption(subnetId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (optionId: number) => {
      await api.delete(`/dhcp/options/${optionId}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpOptions(subnetId) })
    },
  })
}

export function useDHCPLeases(subnetId: number) {
  return useQuery<DHCPLease[]>({
    queryKey: queryKeys.dhcpLeases(subnetId),
    queryFn: async () => {
      const { data } = await api.get(`/dhcp/subnets/${subnetId}/leases`)
      return data
    },
    enabled: subnetId > 0,
    refetchInterval: 15000,
  })
}

export function useDHCPActiveLeases(instanceId?: number) {
  return useQuery<DHCPLease[]>({
    queryKey: queryKeys.dhcpLeasesActive(instanceId),
    queryFn: async () => {
      const { data } = await api.get('/dhcp/leases/active', {
        params: instanceId ? { instance_id: instanceId } : undefined,
      })
      return data
    },
    enabled: (instanceId ?? 0) > 0,
    refetchInterval: 20000,
  })
}

export function useReleaseDHCPLease(subnetId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (leaseId: number) => {
      const { data } = await api.delete(`/dhcp/leases/${leaseId}`)
      return data as DHCPLeaseReleaseResponse
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpLeases(subnetId) })
      queryClient.invalidateQueries({ queryKey: queryKeys.dhcpLeasesActive() })
      queryClient.invalidateQueries({ queryKey: ['dhcp-subnets'] })
    },
  })
}

// LLM Config hooks
export function useLLMConfig(options?: Partial<UseQueryOptions<LLMConfig>>) {
  return useQuery<LLMConfig>({
    queryKey: ['llm-config'],
    queryFn: async () => {
      const { data } = await api.get('/assistant/config')
      return data
    },
    ...options,
  })
}

export function useUpdateLLMConfig() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (config: LLMConfig) => {
      const { data } = await api.post('/assistant/config', config)
      return data as LLMConfig
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['llm-config'] })
    },
  })
}

// LLM Admin hooks
export function useLLMProviders(options?: Partial<UseQueryOptions<LLMProvider[]>>) {
  return useQuery<LLMProvider[]>({
    queryKey: queryKeys.llmProviders,
    queryFn: async () => {
      const { data } = await api.get('/admin/llm/providers')
      return data
    },
    ...options,
  })
}

export function useCreateLLMProvider() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (provider: LLMProviderCreate) => {
      const { data } = await api.post('/admin/llm/providers', provider)
      return data as LLMProvider
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmProviders })
    },
  })
}

export function useUpdateLLMProvider() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...update }: { id: number } & LLMProviderUpdate) => {
      const { data } = await api.patch(`/admin/llm/providers/${id}`, update)
      return data as LLMProvider
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmProviders })
    },
  })
}

export function useDeleteLLMProvider() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      await api.delete(`/admin/llm/providers/${id}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmProviders })
      queryClient.invalidateQueries({ queryKey: queryKeys.llmModels() })
    },
  })
}

export function useTestLLMProvider() {
  return useMutation({
    mutationFn: async ({ id, model }: { id: number; model?: string }) => {
      const { data } = await api.post(`/admin/llm/providers/${id}/test`, model ? { model } : {})
      return data as { status: string; response: string; model?: string }
    },
  })
}

export function useLLMModels(providerId?: number, options?: Partial<UseQueryOptions<LLMModel[]>>) {
  return useQuery<LLMModel[]>({
    queryKey: queryKeys.llmModels(providerId),
    queryFn: async () => {
      const { data } = await api.get('/admin/llm/models', { params: providerId ? { provider_id: providerId } : undefined })
      return data
    },
    ...options,
  })
}

export function useCreateLLMModel() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (model: LLMModelCreate) => {
      const { data } = await api.post('/admin/llm/models', model)
      return data as LLMModel
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmModels() })
    },
  })
}

export function useUpdateLLMModel() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...update }: { id: number } & LLMModelUpdate) => {
      const { data } = await api.patch(`/admin/llm/models/${id}`, update)
      return data as LLMModel
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmModels() })
    },
  })
}

export function useDeleteLLMModel() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      await api.delete(`/admin/llm/models/${id}`)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmModels() })
    },
  })
}

export function useSyncLLMModels() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (providerId: number) => {
      const { data } = await api.post(`/admin/llm/providers/${providerId}/models/sync`)
      return data as LLMModelSyncResponse
    },
    onSuccess: (_, providerId) => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmModels() })
      queryClient.invalidateQueries({ queryKey: queryKeys.llmModels(providerId) })
    },
  })
}

export function useDiscoverLLMModels(providerId: number | null, options?: Partial<UseQueryOptions<LLMModelDiscoveryResponse>>) {
  return useQuery<LLMModelDiscoveryResponse>({
    queryKey: [...queryKeys.llmModels(providerId ?? undefined), 'discovered'],
    queryFn: async () => {
      const { data } = await api.get(`/admin/llm/providers/${providerId}/models/discover`)
      return data
    },
    enabled: !!providerId,
    ...options,
  })
}

export function useLLMUseCaseConfigs(options?: Partial<UseQueryOptions<LLMUseCaseConfig[]>>) {
  return useQuery<LLMUseCaseConfig[]>({
    queryKey: queryKeys.llmUseCaseConfigs,
    queryFn: async () => {
      const { data } = await api.get('/admin/llm/use-cases')
      return data
    },
    ...options,
  })
}

export function useUpdateLLMUseCaseConfig() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...update }: { id: number } & LLMUseCaseConfigUpdate) => {
      const { data } = await api.patch(`/admin/llm/use-cases/${id}`, update)
      return data as LLMUseCaseConfig
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.llmUseCaseConfigs })
    },
  })
}

// LDAP Config hooks
export function useLDAPConfig(options?: Partial<UseQueryOptions<LDAPConfig | null>>) {
  return useQuery<LDAPConfig | null>({
    queryKey: ['ldap-config'],
    queryFn: async () => {
      const { data } = await api.get('/auth/ldap-config')
      return data as LDAPConfig | null
    },
    ...options,
  })
}

export function useUpdateLDAPConfig() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (config: LDAPConfig) => {
      const { data } = await api.post('/auth/ldap-config', config)
      return data as LDAPConfig
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['ldap-config'] })
    },
  })
}

export function useDeleteLDAPConfig() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      await api.delete('/auth/ldap-config')
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['ldap-config'] })
    },
  })
}

export function useTestLDAPConnection() {
  return useMutation({
    mutationFn: async (config: LDAPConfig) => {
      const { data } = await api.post('/auth/test-ldap', config)
      return data as { status: string; message: string }
    },
  })
}
