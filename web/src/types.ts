/** Panel JSON API TypeScript mirrors (B5/T5.3; PDW-API).
 *
 * Shapes mirror `app/panel/api/serializers.py` + the route response dicts:
 * snake_case keys, ISO-8601 datetime strings, nullable timestamps.
 * Kept in the SPA so components never invent their own field names.
 */

export type Role = 'admin' | 'operador' | 'tecnico';

export interface User {
  id?: number;
  username: string;
  role: Role;
  name?: string | null;
}

export interface SelfProfile extends User {
  id: number;
  email: string | null;
  name: string | null;
  phone: string | null;
  position: string | null;
}
export interface SelfProfileUpdate { name: string | null; phone: string | null; }
export interface SelfProfileUpdateResponse { user: Pick<SelfProfile, 'name' | 'phone'>; }
export interface SelfPasswordChange { current_password: string; new_password: string; }

export interface PanelSession {
  id: number;
  user_agent: string | null;
  created_at: string;
  last_used_at: string;
  current: boolean;
}
export interface PanelSessionsResponse { sessions: PanelSession[]; }

export interface AdminUser { id: number; username: string; role: Role; active: boolean; email: string | null; name: string | null; phone: string | null; position: string | null; locked_until: string | null; failed_logins: number; }
export type AdminUserProfileUpdate = Pick<AdminUser, 'email' | 'name' | 'phone' | 'position'>;
export interface AdminUsersResponse { users: AdminUser[]; }
export interface ThreadToolPolicy { available: string[]; opt_in_enabled: string[]; inherited: boolean; }
export interface ThreadResourcesSelection { project_files: number[]; skills: string[]; }
export interface ThreadResourceFile { id: number; filename: string; content_type: string; size: number; }
export interface ThreadResourceSkill { name: string; description: string; }
export interface ThreadResourcesAvailable { project_files: ThreadResourceFile[]; skills: ThreadResourceSkill[]; }
export interface ThreadResources { resources: ThreadResourcesSelection; available: ThreadResourcesAvailable; inherited: boolean; }
export interface StopThreadRunResponse { status: 'stopping' | 'cancelled'; run_id: string; }
export interface GlobalSkill { name: string; description: string; scope: "global"; body: string | null; }
export interface SkillsCatalogResponse { skills: GlobalSkill[]; }
export interface Project { id: number; slug: string; name: string; purpose: string; status: 'active' | 'archived'; created_at: string | null; updated_at: string | null; }
export interface ProjectsResponse { projects: Project[]; }
export type ProjectStatusFilter = 'active' | 'archived' | 'all';
export interface ProjectDeleteCounts { threads: number; messages: number; files: number; folders: number; kb_documents: number; kb_chunks: number; memories: number; artifacts: number; attachments: number; }
export interface ProjectDeletionImpactResponse { impact: ProjectDeleteCounts; }
export interface ProjectDeleteResponse { ok: true; deleted: ProjectDeleteCounts; }
export interface ProjectMoveFilesResponse { ok: true; files: number; folders: number; }
export interface ProjectFile { id: number; project_id: number; filename: string; content_type: string; size: number; sha256: string; status: string; kb_document_id: number | null; folder_id: number | null; created_at: string | null; }
export interface ProjectFilesResponse { files: ProjectFile[]; }
export interface ProjectFolder { id: number; project_id: number; parent_id: number | null; name: string; created_at: string | null; }
export interface ProjectFoldersResponse { folders: ProjectFolder[]; }
export interface ProjectDetailResponse { project: Project; }
export interface ProjectAgent { key: string; name: string; role: string; description: string; read_only: boolean; }
export interface ProjectRunStatus { status: string; tool?: string | null; at?: string | null; }
export interface ProjectAgentsResponse { agents: ProjectAgent[]; latest_run: ProjectRunStatus | null; }
export interface ProjectCandidate { slug: string; name: string; similarity: number; }
export interface ProjectCreateRequest { slug: string; name: string; purpose: string; }
export interface ProjectCreateResponse { project: Project; }

export interface Rule {
  id: number;
  name: string;
  event_type: string;
  conditions: Record<string, string | number | boolean | null>;
  channel: string;
  cooldown_seconds: number;
  enabled: boolean;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface AutomationRulesResponse { rules: Rule[]; }
export interface AutomationRuleResponse { rule: Rule; }

export interface AutomationRecipeParameter { key: string; label: string; type: string; required: boolean; default: unknown; }
export interface AutomationRecipe { recipe_id: string; name: string; description: string; category: string; trigger_kind: string; event_type: string; channel_allowed: string[]; recipient_target: string; content: string; cooldown_seconds: number; parameters: AutomationRecipeParameter[]; email_backup_allowed?: boolean; }
export type AutomationSendModality = 'single' | 'simultaneous' | 'fallback';
export interface AutomationInstallation { id: number; recipe_id: string; parameters: Record<string, unknown>; enabled: boolean; send_modality?: AutomationSendModality; primary_channel?: string | null; created_by: string; created_at: string | null; updated_at: string | null; }
export interface AutomationRecipesResponse { recipes: AutomationRecipe[]; }
export interface AutomationInstallationsResponse { installations: AutomationInstallation[]; }
export interface AutomationInstallationResponse { installation: AutomationInstallation; }
export interface AutomationImpact { cancelled: number; in_flight: number; }
export interface AutomationPreviewDestination {
  channel: string;
  role: 'channel' | 'primary' | 'secondary' | 'backup';
  recipients: string[];
  dynamic: boolean;
  empty_reason: 'missing_recipient' | 'inherited_category_empty' | null;
}
export interface AutomationPreviewItem {
  event_type: string;
  entity_type: string;
  entity_id: string;
  dedupe_key: string;
  recipient: string | null;
  channel?: string | null;
  customer_id: number | null;
  appointment_id: number | null;
  due_at: string | null;
  outcome: 'enqueue' | 'skip';
  reason: string | null;
}
export interface AutomationPreviewResponse {
  installation_id: number;
  recipe_id: string;
  trigger_kind: string | null;
  enabled: boolean;
  send_modality?: AutomationSendModality;
  primary_channel?: string | null;
  destinations?: AutomationPreviewDestination[];
  generated_at: string;
  eligibility_floor: string;
  items: AutomationPreviewItem[];
  summary: { total: number; enqueue: number; skip: number };
}

export interface MetaTemplateRegistryStatus { present: boolean; approved: boolean; version: number | null; id: number | null; }
export interface MetaTemplateEntry {
  id: number | null;
  name: string;
  language: string | null;
  category: string | null;
  status: string | null;
  meta_template_id: string | null;
  rejected_reason: string | null;
  header: string | null;
  body: string | null;
  variable_count: number | null;
  last_synced_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  missing: boolean;
  extra: boolean;
  event: string | null;
  setting_key: string | null;
  consumer: string | null;
  parameters: string[];
  renderer: boolean;
  registry: MetaTemplateRegistryStatus;
}
export interface MetaTemplatesResponse { templates: MetaTemplateEntry[]; last_synced_at: string | null; }
export interface RegisteredLocalTemplate {
  id: number;
  event: string;
  channel: string;
  locale: string;
  version: number;
  content: string;
  required_variables: string[];
  approved: boolean;
  smtp_allowed: boolean;
  created_at: string | null;
}
export interface RegisterLocalMetaTemplateResponse { ok: true; template: RegisteredLocalTemplate; }

export type NotificationOperationChannel = 'whatsapp' | 'email' | 'push' | 'panel';
export type NotificationOperationStatus = 'pending' | 'sending' | 'sent' | 'retryable' | 'failed' | 'permanently_failed' | 'cancelled';

export interface NotificationOperationAttempt {
  attempt_number: number;
  status: string;
  error: string | null;
  external_id: string | null;
  provider_status: string | null;
  provider_error: string | null;
  provider_status_at: string | null;
  created_at: string | null;
}

/** Mirror of `to_notification_dict`: the operation's own state machine plus the
 *  provider delivery axis (F4 S2) and its ordered attempt log (F5 S2). */
export interface NotificationOperation {
  id: number;
  recipient: string;
  channel: NotificationOperationChannel;
  source_entity: string;
  source_id: string;
  status: NotificationOperationStatus;
  attempts: number;
  error: string | null;
  next_attempt_at: string | null;
  last_attempt_at: string | null;
  delivered_at: string | null;
  provider_status: string | null;
  provider_error: string | null;
  action: 'retry' | null;
  created_at: string | null;
  content: string;
  max_attempts: number;
  provider_status_at: string | null;
  attempts_log: NotificationOperationAttempt[];
}

export interface NotificationOperationGroupFailure {
  operation_id: number;
  channel: string;
  recipient: string;
  error: string | null;
}
export interface NotificationOperationGroup {
  event_id: number;
  operation_ids: number[];
  status: 'partial' | 'failed' | 'complete' | 'in_progress';
  total: number;
  sent: number;
  failed: number;
  failures: NotificationOperationGroupFailure[];
}
export interface NotificationOperationsResponse { operations: NotificationOperation[]; groups?: NotificationOperationGroup[]; }
export interface NotificationOperationResponse { ok: true; operation: NotificationOperation; }
export interface SendTestNotificationRequest { channel: 'whatsapp' | 'email'; recipient: string; message: string; }
export interface AuthorizedTestRecipient { name: string; channel: 'whatsapp' | 'email'; recipient: string; }
export interface AuthorizedRecipientsResponse { recipients: AuthorizedTestRecipient[]; }

export interface LoginResponse {
  ok: true;
  id: number;
  role: Role;
}

export type CustomerState = 'nuevo' | 'contactado' | 'pendiente' | 'agendado' | 'en_evaluacion' | 'finalizado' | 'cancelado' | 'postventa';

export interface Customer {
  id: number;
  phone_e164: string | null;
  name: string | null;
  email: string | null;
  comuna: string | null;
  address: string | null;
  state: CustomerState;
  allowed_transitions?: CustomerState[];
  consent_status: boolean;
  consent_at: string | null;
  created_at: string | null;
  archived_at?: string | null;
  possible_new_cycle?: boolean;
}

export interface CustomerEquipment {
  id: number;
  customer_id: number;
  equipment_type: string | null;
  brand: string | null;
  model: string | null;
  age: string | null;
  details: string | null;
  source_conversation_id: number | null;
  identification_status: 'confirmed' | 'pending' | 'unverified';
  merged_into_id: number | null;
  merged_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface CustomerCreateRequest { phone: string; name?: string; email?: string; comuna?: string; address?: string; }
export interface CustomerProfileUpdateRequest { name?: string | null; email?: string | null; comuna?: string | null; address?: string | null; }
export interface CustomerMutationResponse { customer: Customer; impact?: ImpactCounts; }
export interface ClientMergeCounts { conversations: number; cases: number; customer_notes: number; customer_equipment: number; appointments: number; }
export interface ClientMergePreview { survivor_id: number; loser_id: number; moved: ClientMergeCounts; memory_conflicts: number; scalar_conflicts: string[]; }
export interface ClientMergeResponse { survivor: Customer; moved: ClientMergeCounts; }

export interface CustomerNote {
  id: number;
  customer_id: number;
  note: string;
  author: string | null;
  created_at: string | null;
}

export interface ClientStateMutationResponse { ok: true; state: CustomerState; }
export interface ClientNoteMutationResponse { ok: true; note: CustomerNote; }

export type MemoryType =
  | 'decision'
  | 'discovery'
  | 'pattern'
  | 'preference'
  | 'customer_memo'
  | 'summary'
  | 'session'
  | 'prompt';

export type MemoryStatus = 'active' | 'needs_review' | 'archived';

/** Memory row mirroring to_memory_dict() (MEM-6 panel /clients/{id}/memories). */
export interface Memory {
  id: number;
  scope: string;
  entity_id: string;
  tipo: MemoryType;
  titulo: string;
  contenido: string;
  topic_key: string;
  pin: boolean;
  status: MemoryStatus;
  /** Conversation the row was captured from; null for a memory written outside one. */
  origin_thread_id?: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface MemoriesResponse {
  memories: Memory[];
}

/** One row of the assistant's owner-scoped memory audit surface. */
export interface AssistantMemory {
  id: number;
  titulo: string;
  contenido: string;
  tipo: string;
  topic_key: string;
  created_at: string | null;
  updated_at: string | null;
  review_after: string | null;
  /** Present on the project axis; the user axis keeps its historical shape. */
  axis?: 'project';
  proyecto?: string;
}

export interface AssistantProjectMemories {
  slug: string;
  name: string;
  memories: AssistantMemory[];
}

export interface AssistantMemoriesResponse {
  memories: AssistantMemory[];
  project?: AssistantProjectMemories;
}

export type MemoryRelationKind = 'supersedes' | 'conflicts' | 'related' | 'compatible' | 'scoped' | 'not_conflict';
export interface MemoryRelation {
  id: number;
  memory_a: Memory;
  memory_b: Memory;
  relation: MemoryRelationKind;
  confidence: number;
  reason: string | null;
  source: string;
  human_resolved_at: string | null;
  created_at: string | null;
}
export interface PendingMemoryRelationsResponse { relations: MemoryRelation[]; }

export interface PanelNotification { id: number; user_id: number; operation_id: number; title: string; content: string; source: string; source_entity?: string | null; source_id?: string | null; channel: string | null; status: string; read_at: string | null; created_at: string | null; }
export interface NotificationsResponse { notifications: PanelNotification[]; }
export interface NotificationPreference { event: string; enabled: boolean; updated_at: string | null; }
export interface NotificationPreferencesResponse { preferences: NotificationPreference[]; }

export type NotificationRecipientChannel = 'whatsapp' | 'email';
export interface NotificationRecipient {
  id: number;
  category: string;
  name: string;
  channel: NotificationRecipientChannel;
  value: string;
  created_by: string;
  updated_by: string;
  created_at: string | null;
  updated_at: string | null;
}
export interface NotificationRecipientCategory {
  category: string;
  label: string;
  missing: boolean;
  recipients: NotificationRecipient[];
}
export interface NotificationRecipientsResponse { categories: NotificationRecipientCategory[]; }
export interface NotificationRecipientResponse { recipient: NotificationRecipient; }
export interface NotificationRecipientCreateRequest {
  category: string;
  name: string;
  channel: NotificationRecipientChannel;
  value: string;
}
export interface NotificationRecipientUpdateRequest {
  name: string;
  channel: NotificationRecipientChannel;
  value: string;
}
export interface NotificationRecipientDeleteResponse { ok: true; }

export type InternalChatStatus = 'processing' | 'processed' | 'failed' | 'approval_pending' | 'rejected' | 'cancelled';
export interface AssistantPlan { tool?: string | null; arguments?: Record<string, unknown>; summary?: string; status?: string; requires_approval?: boolean; }
export type ProjectDecisionOption = 'selected_slug' | 'create_distinct' | 'create_anyway';
export interface ProjectDecisionCandidate { slug: string; name: string; similarity: number; }
export interface ProjectDecisionEnvelope { operation?: 'create' | 'find'; options?: ProjectDecisionOption[]; candidates?: ProjectDecisionCandidate[]; }
export interface AssistantApprovalEffects {
  entity?: 'case' | 'customer' | string;
  operation?: 'create' | 'merge' | string;
  new_cycle?: boolean;
  /** Server-authored explanation of the new cycle; never derived from plan arguments. */
  new_cycle_message?: string | null;
  [key: string]: unknown;
}
export interface AssistantApproval {
  token?: string;
  token_sha256?: string;
  tool?: string | null;
  arguments?: Record<string, unknown>;
  arguments_sha256?: string;
  expires_at?: string;
  status?: string;
  consumed_at?: string | null;
  project_sha256?: string;
  /** The answer a project approval needs before it can be consumed; absent when it needs none. */
  project_decision?: ProjectDecisionEnvelope | null;
  /** Server-computed consequences covered by this single approval (F2 S14). */
  effects?: AssistantApprovalEffects | null;
}
export interface AssistantEvidence { tool?: string | null; status: string; detail?: string; }
export type AssistantEventType = 'plan' | 'approval' | 'tool' | 'evidence' | 'status' | 'response' | 'error' | 'timeout' | 'handoff';
export interface AssistantEvent { type: AssistantEventType; thread_id: number; run_id: string; sequence: number; plan?: AssistantPlan; approval?: AssistantApproval | null; status?: string; tool?: string | null; evidence?: AssistantEvidence[]; content?: string; error?: string; handoff?: { actions: string[] }; }
export interface AssistantState { stage?: string; recoverable?: boolean; execution_status?: string; approval?: AssistantApproval | null; events?: AssistantEvent[]; }
export interface InternalChatThread { id: number; user_id?: number; title?: string | null; proyecto?: string | null; status: string; assistant_state?: AssistantState; current_plan?: AssistantPlan | null; active_run_id?: string | null; created_at?: string | null; updated_at?: string | null; }
export interface InternalChatMessage { id: number; thread_id?: number; author: Role | 'agent'; content: string; status: InternalChatStatus; error?: string | null; assistant_metadata?: { run_id?: string; approval?: AssistantApproval | null }; created_at?: string | null; completed_at?: string | null; }
export interface InternalChatResponse { thread: InternalChatThread; messages: InternalChatMessage[]; attachments?: AssistantAttachment[]; artifacts?: AssistantArtifact[]; }
export interface InternalChatThreadSummary {
  id: number;
  title: string | null;
  proyecto: string;
  created_at: string | null;
  updated_at: string | null;
  run_status: string | null;
  approval_status: string | null;
  /** Single-line snippet of the latest message; null when it is blank. */
  preview: string | null;
}
export interface InternalChatThreadsResponse { threads: InternalChatThreadSummary[]; }
export interface ActiveRun { thread_id: number; title: string | null; proyecto: string; agent: string; stage: string; run_id: string; updated_at: string | null; }
export interface ActiveRunsResponse { active_runs: ActiveRun[]; }
export interface AssistantAttachment { id: number; thread_id: number; filename: string; kind: string; content_type: string; size: number; created_at?: string | null; }
/** One revision of an artifact; `id` is that revision's artifact id. */
export interface AssistantArtifactVersion { version: number; id: number; size: number; created_at?: string | null; }
export interface AssistantArtifact { id: number; thread_id: number; filename: string; content_type: string; size: number; created_at?: string | null; root_id: number; version: number; versions: AssistantArtifactVersion[]; }
export interface AssistantCapabilityTool { name: string; description: string; read_only: boolean; write: boolean; }
export interface AssistantCapabilities { tools: AssistantCapabilityTool[]; personas: string[]; prompts: string[]; kb_available: boolean; memory_available: boolean; }

export type RealtimeEnvelopeType = 'message' | 'conversation' | 'activity' | 'snapshot' | 'notification' | 'sidebar';
export interface RealtimeEnvelope<T = unknown> { type: RealtimeEnvelopeType; conversation_id?: number | null; data: T; }
export interface RealtimeActivity { id?: number; conversation_id?: number; event: string; cause?: string | null; actor?: string | null; created_at?: string; }
export interface RealtimeSnapshot { conversations: Conversation[]; activity: RealtimeActivity[]; }

export interface Kpis {
  contacts: number;
  motivos: Array<[string, number]>;
  derived: number;
  visit_requests: number;
  window_days: number;
  window_start: string;
  new_customers?: number;
  trend?: DashboardTrendBucket[];
  today?: DashboardToday;
}

export interface DashboardToday {
  tz: string;
  local_date: string;
  appointments_today: Array<{ id: number; service: string; customer_name: string | null; local_start: string; starts_at: string; ends_at: string }>;
  unanswered_conversations: Array<{ id: number; customer_name: string | null; last_message_at: string | null; state: string }>;
  urgent_cases: Array<{ id: number; customer_id: number; conversation_id: number | null; customer_name: string | null; service: string | null; summary: string | null; emergency: boolean; escalated_at: string | null }>;
  /** Real pending-emergency count, not truncated by the card row limit. */
  urgent_cases_total: number;
}

export interface DashboardPeriod { start: string; end: string; timezone: string; }
export interface DashboardTrendBucket { start: string; count: number; }
export interface DashboardDrilldownRow { service?: string; count?: number; [key: string]: unknown; }
export interface DashboardMetrics {
  contacts: number;
  cases: number;
  appointments: number;
  notification_health: Record<string, number>;
  automation_outcomes: Record<string, number>;
}
export interface AdvancedDashboardData {
  period: DashboardPeriod;
  metrics: DashboardMetrics;
  trend: DashboardTrendBucket[];
  drilldown?: DashboardDrilldownRow[];
}

export interface ChatbotMetrics {
  conversations: number;
  handoffs: number;
  handoff_rate: number;
  containment_rate: number;
  handoff_reasons: Record<string, number>;
  unknown_intents: number;
  kb_hits: number;
  kb_misses: number;
  kb_hit_rate: number | null;
  turns_to_resolve: number | null;
  cost_per_conversation: number | null;
  window_days: number;
}

export interface ChatbotSignalCounts {
  escalation: number;
  unknown_intent: number;
  kb_miss: number;
}

export interface ChatbotSignalConversation {
  conversation_id: number;
  customer_id: number;
  wa_phone: string | null;
  state: string;
  last_message_at: string | null;
  signals: ChatbotSignalCounts;
}

export interface ChatbotSignalConversations {
  window_days: number;
  signal: string;
  conversations: ChatbotSignalConversation[];
}

export interface ImpactCounts {
  open_cases: number;
  future_visits: number;
  active_conversations: number;
  pending_commitments: number;
  pending_notifications: number;
  pending_automations: number;
}

export interface Conversation {
  id: number;
  customer_id: number;
  wa_phone: string | null;
  state: string;
  responsible_id?: number | null;
  version?: number;
  latest_inbound_at: string | null;
  reply_window_open: boolean;
  /** F1 (S22/D4): ISO deadline of the 24-hour reply window, projected by the backend. */
  reply_window_expires_at?: string | null;
  delivery_summary: Record<DeliveryStatus, number>;
  summary: string | null;
  last_message_at: string | null;
  created_at: string | null;
  closed_at: string | null;
  customer?: CustomerSummary | null;
  case?: CaseSummary | null;
  case_id?: number | null;
  emergency?: boolean;
  acknowledged_at?: string | null;
  ack_by?: string | null;
  case_status?: string | null;
  case_priority?: string | null;
  captured_data?: Record<string, unknown> | null;
}

export type CustomerSummary = Pick<Customer, 'id' | 'name' | 'phone_e164'> & { comuna?: string | null; address?: string | null };
export interface CaseSummary {
  id: number;
  service: string;
  priority: string;
  status: string;
  emergency: boolean;
  summary: string | null;
  acknowledged_at: string | null;
  ack_by?: string | null;
  closed_at: string | null;
}

export interface QueueCounts {
  all: number;
  human: number;
  emergency: number;
  case: number;
  closed: number;
}

export interface ConversationsResponse {
  items?: Conversation[];
  total?: number;
  offset?: number;
  limit?: number;
  counts?: QueueCounts;
  conversations?: Conversation[];
}

export interface ActiveConversation {
  id: number;
  customer_name: string | null;
  state: ConversationState | string;
  last_message_at: string | null;
}
export interface ActiveConversationsResponse { conversations: ActiveConversation[]; }

export type MessageDirection = 'inbound' | 'outbound';

export interface MessageLocation {
  latitude: number;
  longitude: number;
  name?: string;
  address?: string;
  url?: string;
}

export interface Message {
  id: number;
  conversation_id: number;
  direction: MessageDirection;
  msg_type: string;
  text: string | null;
  media_url: string | null;
  location?: MessageLocation;
  media_available?: boolean;
  media_download_url?: string | null;
  caption?: string | null;
  filename?: string | null;
  created_at: string | null;
  author_id?: number | null;
  request_id?: string | null;
  delivery_status?: DeliveryStatus | null;
  delivery_error?: string | null;
  delivery_attempts?: number;
  delivered_at?: string | null;
  /** F1 retry projection (S11/S23). The backend owns eligibility; the panel only renders it.
   *  `retry_next_step` names the permitted next action (`take_control`, `use_approved_template`, …). */
  retry_eligible?: boolean;
  retry_reason?: string | null;
  retry_detail?: string | null;
  retry_next_step?: string | null;
}

export type ConversationState = 'bot' | 'human' | 'closed';
export type DeliveryStatus = 'pending' | 'sending' | 'sent' | 'failed' | 'unknown';

export interface PendingEmergency {
  id: number;
  summary: string | null;
  service: string | null;
  escalated_at: string | null;
  created_at: string | null;
}

export interface ConversationThread {
  conversation: Conversation;
  messages: Message[];
  messages_total: number;
  /** Pending emergencies that block conversation content until explicitly acknowledged. */
  pending_emergencies?: PendingEmergency[];
  content_locked?: boolean;
}

export interface AcknowledgeCaseResponse {
  ok: boolean;
  acknowledged: boolean;
  case: Case;
}

/** One approved WhatsApp template the operator may send from a conversation.
 *  Mirrors `GET /panel/api/conversations/{id}/templates` (F6a): `content` is
 *  the local registry copy with `{param}` placeholders. */
export interface ConversationTemplate {
  event: string;
  name: string;
  language: string;
  parameters: string[];
  content: string;
}

export interface ConversationTemplatesResponse {
  ok: true;
  templates: ConversationTemplate[];
}

export interface UserRef {
  id: number;
  username: string;
}

export interface TechniciansResponse { technicians: UserRef[]; }

export interface TechnicianScheduleEntry { weekday: number; opens_at: string; closes_at: string; }
export interface TechnicianScheduleResponse { technician_id: number; schedule: TechnicianScheduleEntry[]; }

export interface Case {
  id: number;
  conversation_id: number | null;
  customer_id: number | null;
  created_at: string | null;
  service: string | null;
  amount: number | null;
  priority: string;
  status: string;
  emergency: boolean;
  responsible_id: number | null;
  summary: string | null;
  escalated_at: string | null;
  closed_at: string | null;
  evaluation_started_at?: string | null;
  evaluation_started_by?: string | null;
  archived_at?: string | null;
  acknowledged_at: string | null;
  ack_by: string | null;
  customer: Customer;
}

export interface CasesResponse {
  cases: Case[];
  users: UserRef[];
}

export interface ManualCaseRequest { customer_id: number; service: string; summary?: string; request_id?: string; confirm_new_cycle?: boolean; }

export type DocFormat = 'pdf' | 'md' | 'csv' | 'docx' | 'xlsx';
export type KbVisibility = 'customer' | 'internal';

export interface Doc {
  id: number;
  project_id: number | null;
  title: string;
  format: DocFormat;
  version: number;
  active_version: number;
  active: boolean;
  visibility: KbVisibility;
  provider: string | null;
  model: string | null;
  cost_meta: number | null;
  created_at: string | null;
}

export interface KbDocument extends Doc {
  content: string;
}

export interface DocsResponse {
  docs: Doc[];
}
export interface KbMutationResponse { ok: true; doc: Doc; }
export interface KbSearchResult {
  document_id: number;
  title: string;
  version: number;
  chunk_index: number;
  content: string;
  source_meta: Record<string, unknown> | null;
  similarity: number;
}
export interface KbSearchResponse { results: KbSearchResult[]; }

export interface SpendSnapshot {
  date: string;
  conversation_spend: number | null;
  conversation_limit: number;
  conversation_percent: number | null;
  daily_spend: number;
  daily_limit: number;
  daily_percent: number;
  mode: string;
}

export interface SmtpEmailSettings {
  host: string;
  port: number;
  from_address: string;
  user: string;
  tls: 'none' | 'starttls' | 'ssl';
  password: { configured: boolean; masked: string };
}

export type TarifaService =
  | "visita_tecnica"
  | "mantencion_calefont"
  | "mantencion_caldera"
  | "lavado_red";

export interface TarifaRango {
  desde_mes: number;
  hasta_mes: number;
  valor: number;
}

export interface Settings {
  model_api_key: { configured: boolean; source: 'env' | 'panel' | 'none'; masked: string };
  scope_rules: Record<string, string>;
  keywords: string[];
  tone: string;
  /** Canonical option lists served by GET /settings; absent against an older backend. */
  options?: { tones: string[]; tarifa_labels: Record<string, string> };
  messages: {
    greeting: string;
    greeting_short: string;
    greeting_name: string;
    greeting_short_name: string;
    greeting_resume: string;
    greeting_resume_topic: string;
    smalltalk: string;
    social: string;
    cannot_answer: string;
    clarification: string;
    confusion: string;
    cannot_understand_offer: string;
    kb_miss_offer: string;
    farewell: string;
    out_of_hours: string;
  };
  templates: Array<{ id: string; text: string }>;
  hours: {
    timezone: string;
    schedule: Array<{ days: number[]; open: string; close: string }>;
  };
  tarifa: Record<TarifaService, TarifaRango[]>;
  coverage: string[];
  service_durations: Record<string, number>;
  booking: { lead_hours: number };
  chat: { burst_idle_seconds: number };
  conversation_limit: number;
  daily_limit: number;
  meta_cost: number;
  /** S5: admin-only diagnostic simulation flag; additive for older backends. */
  chatbot?: { simulation_enabled: boolean };
  snapshot: SpendSnapshot;
  email: SmtpEmailSettings;
  /** S12: effective persona text (override or bundled file) per prompt file. */
  persona: {
    orchestrator: string;
    orchestrator_brief: string;
    customized: boolean;
  };
  /** S13: effective safety protocol the emergency node delivers. */
  emergency: {
    safety_instructions: string[];
    contacts: string[];
    notify_message: string;
    customized: boolean;
  };
  /** S10/S18: effective conduct plus the closed option lists the panel renders. */
  conduct: {
    orden: string[];
    redaccion: string;
    max_preguntas_por_mensaje: number;
    derivaciones: string[];
    customized: boolean;
    options: {
      fields: Array<{ value: string; label: string }>;
      redaccion: string[];
      max_preguntas_por_mensaje: number[];
      derivaciones: string[];
    };
  };
  /** S7/S18: effective capture-question wording, limited to the effective order. */
  capture_questions: {
    questions: Record<string, string>;
    customized: boolean;
  };
  /** S8/S18: effective deterministic replies plus the slots each key accepts. */
  reply_texts: {
    texts: Record<string, string>;
    slots: Record<string, string[]>;
    customized: boolean;
  };
}

/** One audited state of an editable scope (S12/S13). `null` = built-in default. */
export interface SettingsVersionEntry {
  version: number;
  created_at: string;
  actor: string;
  content: Record<string, unknown> | null;
}

export interface SettingsVersionsResponse {
  versions: SettingsVersionEntry[];
}

export interface SettingsDiffResponse {
  diff: Record<string, string>;
}

export interface ClientFichaResponse {
  customer: Customer;
  history: {
    conversations: Array<{
      id: number;
      state: string;
      summary: string | null;
      created_at: string | null;
      closed_at: string | null;
    }>;
    cases: Array<{
      id: number;
      conversation_id: number | null;
      customer_id: number | null;
      created_at: string | null;
      service: string;
      amount: number | null;
      priority: string;
      status: string;
      emergency: boolean;
      responsible_id: number | null;
      summary: string | null;
      captured?: CapturedFields | null;
      escalated_at: string | null;
      closed_at: string | null;
      evaluation_started_at?: string | null;
      evaluation_started_by?: string | null;
      archived_at?: string | null;
      acknowledged_at: string | null;
      ack_by: string | null;
      is_open: boolean;
    }>;
    messages: Array<{
      id: number;
      conversation_id: number;
      direction: string;
      msg_type: string;
      text: string | null;
      media_url: string | null;
      created_at: string | null;
    }>;
    messages_total: number;
    appointments: Appointment[];
    appointments_total: number;
    upcoming_appointments: Appointment[];
    conversations_total: number;
  };
  notes: CustomerNote[];
  /** CR-7: latest customer_memo (empty string when none yet). */
  memo: string;
  states: CustomerState[];
  users: UserRef[];
}

export interface Appointment {
  id: number;
  service: string;
  customer_id: number;
  case_id: number;
  technician_id: number;
  local_start: string;
  timezone: string;
  starts_at: string;
  ends_at: string;
  duration_minutes: number;
  status: string;
  calendar_status?: string | null;
  calendar_error?: string | null;
  /** Technician field position (S5); present only on the technician detail.
   *  Orthogonal to `status` — the visit lifecycle is `status`. */
  technician_state?: TechnicianVisitState | null;
  technician_state_at?: string | null;
}

/** `en_route` / `arrived` — the field visit-state axis (S5), never a `status`. */
export type TechnicianVisitState = 'en_route' | 'arrived';

/** Per quick action, when a resend unlocks (S7); `null` means not cooling down. */
export interface TechnicianQuickActionAvailability {
  resend_available_at: string | null;
}

export interface AppointmentHistoryEntry {
  id: number;
  actor: string;
  action: string;
  from_status: string | null;
  to_status: string;
  details: Record<string, unknown> | null;
  created_at: string;
}

export type CapturedFields = Record<string, string>;

export interface AppointmentDetail {
  appointment: Appointment & { history: AppointmentHistoryEntry[] };
  customer: { id: number; name: string | null; address: string | null; comuna: string | null };
  case: { id: number; conversation_id: number | null };
  conversation_summary: string | null;
  conversation_captured?: CapturedFields | null;
  /** Technician quick-action cooldowns (S7); present only on the technician detail. */
  quick_actions?: Record<TechnicianVisitState, TechnicianQuickActionAvailability>;
}

export type AppointmentSyncStatus = 'pending' | 'synced' | 'failed';

export interface AgendaAppointment {
  id: number;
  service: string;
  customer_id: number;
  customer_name: string | null;
  customer_address?: string | null;
  customer_comuna?: string | null;
  case_id: number | null;
  case_name: string | null;
  technician_id: number | null;
  technician_name: string | null;
  local_start: string;
  timezone: string;
  starts_at: string;
  ends_at: string;
  duration_minutes?: number;
  status: string;
  /** Technician field position (S9) — the office semaphore reads it off the
   *  agenda list. Always present, `null` until the technician marks it. */
  technician_state?: TechnicianVisitState | null;
  technician_state_at?: string | null;
  sync: { status: AppointmentSyncStatus; error: string | null; retry: boolean };
}

export interface AgendaResponse {
  appointments: AgendaAppointment[];
}

export interface OverdueAppointmentsResponse {
  appointments: AgendaAppointment[];
}

export type AppointmentClosureOutcome = 'completed' | 'no_show';
export interface BulkAppointmentCloseResult {
  id: number;
  ok: boolean;
  outcome: AppointmentClosureOutcome;
  error: string | null;
}
export interface BulkAppointmentCloseResponse {
  closed: number;
  failed: number;
  results: BulkAppointmentCloseResult[];
}

export interface AppointmentCreateRequest {
  service: string;
  customer_id: number;
  case_id: number;
  technician_id: number;
  local_date: string;
  local_time: string;
  timezone: string;
  duration_minutes: number;
  request_id?: string;
  confirm_new_cycle?: boolean;
}

export interface AppointmentMutationResponse {
  ok: true;
  appointment: Appointment;
}

export interface TechnicianCustomer {
  name: string | null;
  address: string | null;
  comuna: string | null;
}

export interface TechnicianAppointment {
  id: number;
  service: string;
  local_start: string;
  starts_at: string;
  ends_at: string;
  timezone: string;
  /** `booked | cancelled | completed | no_show` — the technician must be able to
   *  tell a cancelled visit from a booked one without leaving the agenda. */
  status: string;
  /** Safety properties of the visit, distinct from the appointment workflow status. */
  emergency: boolean;
  priority: string | null;
  customer: TechnicianCustomer;
  case_summary: string | null;
}

export interface TechnicianAgendaResponse {
  appointments: TechnicianAppointment[];
}

/** Allow-listed visit detail the technician reads (S2/S3): narrower than the
 *  operator `AppointmentDetail` — no change history, no conversation summary,
 *  no customer phone/email/consent. */
export interface TechnicianAppointmentDetail {
  appointment: Omit<Appointment, 'history'>;
  customer: { id: number; name: string | null; address: string | null; comuna: string | null };
  case: { id: number; conversation_id: number | null };
  quick_actions: Record<TechnicianVisitState, TechnicianQuickActionAvailability>;
}

/** Backups gateway status (`GET /panel/api/backups/status`). Same-origin
 *  gateway contract; every field may be absent on partial/degraded responses. */
export type BackupSystemState = 'healthy' | 'stale' | 'generation_failed' | 'unconfigured' | 'unavailable';
export interface BackupAttemptInfo {
  at: string | null;
  status: 'ok' | 'failed' | string | null;
  filename?: string | null;
  stage?: string | null;
  error?: string | null;
}
export interface BackupGenerationInfo {
  last_success_at: string | null;
  filename: string | null;
  size_bytes: number | null;
  age_seconds: number | null;
  last_attempt: BackupAttemptInfo | string | null;
}
export interface BackupScheduleInfo {
  backup_schedule: string | null;
  backup_timezone: string | null;
  restore_schedule: string | null;
  restore_timezone: string | null;
  retention_days: number | null;
  next_run_at: string | null;
}
export interface BackupRestoreTestInfo {
  last_success_at: string | null;
  backup_filename: string | null;
  scope: string | string[] | null;
}
export interface BackupStorageInfo {
  available_backups: number | null;
  total_bytes: number | null;
  retention_days: number | null;
}
export interface BackupKeyInfo {
  configured: boolean;
  public_key: string | null;
  fingerprint: string | null;
  registered_at: string | null;
  version: number | null;
}
export interface BackupEntry {
  id: string;
  filename: string;
  created_at: string;
  size_bytes: number;
  format: string;
  integrity: string | null;
  restore_verified: boolean;
  download_available: boolean;
  blocked_reason: string | null;
}
export interface BackupsStatus {
  generated_at?: string | null;
  system_state?: BackupSystemState | string | null;
  generation?: Partial<BackupGenerationInfo> | null;
  schedule?: Partial<BackupScheduleInfo> | null;
  restore_test?: Partial<BackupRestoreTestInfo> | null;
  storage?: Partial<BackupStorageInfo> | null;
  key?: Partial<BackupKeyInfo> | null;
  backups?: BackupEntry[] | null;
}
export interface BackupKeyRegistration {
  passphrase: string;
  public_key: string;
  confirm_custody: true;
  rotate: boolean;
}
export interface BackupAuthorizeResponse {
  ok: true;
  expires_in: number;
  filename: string;
}

/** `GET /panel/api/costs/history` — estimated spend history (S7-S13). */
export type CostHistoryRange = "day" | "week" | "month" | "year" | "custom";
export type CostHistoryBucket = "hour" | "day" | "week" | "month";

export interface CostHistoryPoint {
  start: string;
  chatbot_usd: number;
  assistant_usd: number;
  other_usd: number;
  llm_usd: number;
  meta_usd: number;
  total_usd: number;
  unknown_events: number;
}

export interface CostHistoryTotals {
  chatbot_usd: number;
  assistant_usd: number;
  other_usd: number;
  llm_usd: number;
  meta_usd: number;
  total_usd: number;
  unknown_events: number;
}

export interface CostHistoryResponse {
  range: CostHistoryRange;
  timezone: string;
  from: string;
  to: string;
  bucket: CostHistoryBucket;
  series: CostHistoryPoint[];
  totals: CostHistoryTotals;
  previous: {
    from: string;
    to: string;
    total_usd: number;
    delta_percent: number | null;
    available: boolean;
  };
  lifetime: {
    total_usd: number;
    llm_usd: number;
    meta_usd: number;
    first_recorded_date: string | null;
  };
  tokens: { prompt: number; completion: number; partial: boolean };
  coverage: {
    history_start: string | null;
    partial: boolean;
    unknown_rate_events: number;
    reconstructed_events: number;
    includes_legacy: boolean;
  };
}
