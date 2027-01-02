// Plugin-supplied backends register at runtime, so these are arbitrary
// strings rather than a closed union; the frontend looks up labels,
// badges, capabilities, etc. via `useBackendCatalog()` instead of
// hand-mirroring per-backend constants.
export type Backend = string;
export type SessionTransport = string;
export type SessionSource =
  | "managed"
  | "attached_tmux"
  | "assistant"
  | "telemetry";
export type LaunchMode = "auto" | "direct" | "tmux_wrapper";
export type SessionStatus =
  | "starting"
  | "idle"
  | "waiting_input"
  | "running"
  | "interrupted"
  | "exited"
  | "error";
export type EventKind =
  | "user_input"
  | "agent_output"
  | "tool_call"
  | "tool_result"
  | "approval_request"
  | "status_update"
  | "system_note"
  | "raw_terminal_chunk";

export interface SessionContextUsage {
  used_tokens: number;
  context_window_tokens?: number | null;
  updated_at: string;
  source: Backend;
  breakdown?: Record<string, number>;
}

export type TokenUsageCoverage =
  | "entire_waypoint_session"
  | "tracked_since"
  | "partial";

// Cumulative per-turn token work over a session's tracked life. Distinct from
// SessionContextUsage (the latest context-window occupancy): this can exceed
// the window many times over, so it is never rendered as a percentage.
export interface SessionTokenUsage {
  source: Backend;
  tracked_turns: number;
  totals: Record<string, number>;
  // Provider-safe grand total across turns, or null when categories overlap and
  // no synthesized total is safe (the UI then shows only category totals).
  display_total_tokens?: number | null;
  observed_from: string;
  complete_through: string;
  backfilled_through?: string | null;
  coverage: TokenUsageCoverage;
  coverage_note?: string | null;
  updated_at: string;
}

export interface UsageWindow {
  id: string;
  label: string;
  used_percent: number;
  used_tokens?: number | null;
  limit_tokens?: number | null;
  remaining_tokens?: number | null;
  window_minutes?: number | null;
  resets_at?: string | null;
  reset_description?: string | null;
  // What the window is limited to, such as a model or a feature; absent for the account's own window.
  scope?: string | null;
}

export type UsageLimitSource = "plugin" | "usage_provider";

export interface SessionRateLimitUsage {
  origin?: UsageLimitSource;
  // A backend id for plugin origin, or a provider type otherwise.
  source: string;
  source_label?: string | null;
  stale?: boolean;
  unavailable?: boolean;
  updated_at: string;
  windows: UsageWindow[];
  credits_remaining?: number | null;
  credits_currency?: string | null;
  notes?: string[];
}

export type ContextWatchPhase =
  | "normal"
  | "deferred"
  | "parking"
  | "compacting"
  | "user-held";

export type ContextWatchLevel = "armed" | "first" | "second";

// The slice of a context watch that rides on the watched session's record.
export interface ContextWatchSummary {
  lead_id: string;
  first: number;
  second: number;
  handoff?: string | null;
  phase: ContextWatchPhase;
  level: ContextWatchLevel;
  pair_running?: boolean;
  // The lead is gone, so alerts are held.
  lead_gone?: boolean;
  // Names of the prompt texts the watch overrides.
  overrides?: string[];
  alerted_at?: string | null;
}

export interface SessionUsageDashboardBucket {
  origin: "session";
  backend: Backend;
  account_key: string;
  account_label: string;
  snapshot: SessionRateLimitUsage;
  session_ids: string[];
}

export interface ProviderRateLimitUsage {
  source_id: string;
  updated_at: string;
  windows: UsageWindow[];
}

export interface ProviderModelUsage {
  model: string;
  tokens?: number | null;
  cost?: number | null;
}

export interface ProviderUsageMetadata {
  requests_7d?: number | null;
  last_ts?: string | null;
  model_breakdown?: ProviderModelUsage[] | null;
  total_cost_7d?: number | null;
}

export interface ProviderBucketHealth {
  last_success_at?: string | null;
  stale: boolean;
}

export interface ProviderUsageDashboardBucket {
  origin: "provider";
  provider_id: string;
  provider_type: string;
  provider_label: string;
  account_key: string;
  account_label: string;
  snapshot: ProviderRateLimitUsage;
  metadata: ProviderUsageMetadata;
  health: ProviderBucketHealth;
  session_ids: string[];
}

export type UsageDashboardBucket =
  | SessionUsageDashboardBucket
  | ProviderUsageDashboardBucket;

export type ProviderErrorState =
  | "missing_token"
  | "identity_failed"
  | "permission_denied"
  | "usage_unavailable"
  | "network"
  | "unknown";

export interface ProviderUsageStatus {
  provider_id: string;
  provider_type: string;
  provider_label: string;
  enabled: boolean;
  last_attempt_at?: string | null;
  last_success_at?: string | null;
  stale: boolean;
  result_counts: Record<string, number>;
  error_counts: Record<string, number>;
}

export interface UsageDashboardResponse {
  buckets: UsageDashboardBucket[];
  providers: ProviderUsageStatus[];
}

// Account keys are opaque; labels are server-derived.
export interface UsageProviderAccountOption {
  account_key: string;
  account_label: string;
}

export interface UsageProviderOption {
  id: string;
  label: string;
  type: string;
  accounts: UsageProviderAccountOption[];
  status: ProviderUsageStatus;
}

// An existing backend-native thread the assistant can adopt.
export interface AssistantThreadOption {
  id: string;
  title: string;
  // ISO timestamp of last activity: the assistant's own threads share the
  // "Personal Assistant" title, so a picker leans on this to tell them apart.
  updatedAt: string | null;
  // First-message snippet when the backend provides one; another distinguisher.
  preview: string | null;
}

// The Personal Assistant owner's side of the session settings: its agents and the
// lifecycle actions the Assistant section stages. No other session has one.
export interface AssistantSettingsSource {
  backends: BackendDescriptor[];
  accountProfilesFor: (backend: Backend) => AccountProfile[];
  // Rebuild the assistant on the chosen agent and transport. Changing either
  // starts a fresh thread, since the transport is fixed at launch.
  onSwitchBackend: (
    backend: Backend,
    transport: SessionTransport,
    accountProfileId: string | null,
    usage?: UsageSourceFields,
  ) => Promise<void> | void;
  onAttachThread: (
    backend: Backend,
    threadId: string,
    accountProfileId: string | null,
    usage?: UsageSourceFields,
  ) => Promise<void> | void;
  // Whether files wait in the message box, which a replacement leaves behind.
  filesWaiting?: () => boolean;
  // Lists importable threads for a backend; the caller surfaces discovery failures.
  listThreads: (backend: Backend, accountProfileId: string | null) => Promise<AssistantThreadOption[]>;
}

// Where a fork's conversation starts, when that is not the beginning. "nothing" keeps none of
// it, and takes no end.
export type ForkStart = { kind: "compaction" } | { kind: "summary"; focus: string } | { kind: "message"; sequence: number } | { kind: "nothing" };

// Where it ends, when that is not now.
export type ForkEnd = { kind: "through"; sequence: number } | { kind: "before"; sequence: number } | { kind: "compaction" };

export interface ForkPoints {
  start?: ForkStart;
  end?: ForkEnd;
}

// What a session offers besides the beginning and now; ``null`` is not offered.
export interface ForkOptions {
  // Messages can start and end the fork, from this sequence on.
  messages: { from_sequence: number } | null;
  // The last compaction, which can start a fork and may end one.
  compaction: { at: string | null; ends: boolean } | null;
  summary: { focus: boolean } | null;
  // Set by the client for a server that takes no fork point.
  whole_only?: boolean;
}

export interface SessionRecord {
  id: string;
  backend: Backend;
  source: SessionSource;
  transport: SessionTransport;
  title: string;
  cwd: string;
  launch_target_id?: string | null;
  launch_mode?: LaunchMode;
  repo_name?: string | null;
  branch?: string | null;
  worktree_path?: string | null;
  status: SessionStatus;
  created_at: string;
  updated_at: string;
  last_event_at: string;
  // Per-plugin opaque state. Common keys: `thread_id` (Codex / Claude),
  // `tmux_session` / `tmux_window` / `tmux_pane` / `pid` (tmux fallback).
  // The shape depends on which plugin owns the session — only that
  // plugin's UI code should reach into specific keys.
  transport_state: Record<string, unknown>;
  raw_log_path: string;
  structured_log_path: string;
  pinned_at?: string | null;
  // Unread while last_event_at is later; absent or null reads as read.
  read_at?: string | null;
  focus?: boolean;
  // waiting_input because a finished turn left a question open, with nothing
  // parking the turn: safe to message.
  awaiting_answer?: boolean;
  // Sequence of the todo snapshot dismissed from the task dock; any other
  // snapshot shows the dock again.
  task_dock_dismissed_sequence?: number | null;
  permission_mode?: string | null;
  model?: string | null;
  // The concrete model id the backend actually resolved and ran (e.g.
  // "claude-sonnet-5"), as reported at launch time. Distinct from `model`,
  // which is the user's selection (e.g. the alias "sonnet") and is what
  // relaunch/set-model send. Prefer this for display when present.
  resolved_model?: string | null;
  // The model running because the agent switched away from `model` by itself; `model` stays the
  // chosen one, and a session with none takes the one switched from.
  fallback_model?: string | null;
  effort?: string | null;
  context_usage?: SessionContextUsage | null;
  session_token_usage?: SessionTokenUsage | null;
  rate_limit_usage?: SessionRateLimitUsage | null;
  // Set while the backend watches this session's context window.
  context_watch?: ContextWatchSummary | null;
  args: string[];
  config_overrides: string[];
  // The account/config profile the session launched under (and resumes under
  // across a switch); null when the backend hosts no profiles.
  account_profile_id?: string | null;
  account_profile_label?: string | null;
  usage_limit_source?: UsageLimitSource;
  usage_provider_id?: string | null;
  usage_provider_account_key?: string | null;
}

export type AttachmentKind = "image" | "file";

export type AttachmentOrigin = "task_output" | "tool_result";

export interface AttachmentSpec {
  id: string;
  filename: string;
  mime: string;
  size: number;
  kind: AttachmentKind;
  origin?: AttachmentOrigin | null;
  // A picture's pixels as displayed; absent for other files, unreadable pictures and files stored
  // without them.
  width?: number | null;
  height?: number | null;
}

// A session-stored attachment as returned by the list endpoint: the spec plus
// the upload time (epoch seconds), so the files manager can sort newest-first.
export interface SessionAttachment extends AttachmentSpec {
  uploaded_at: number;
}

export interface EventRecord {
  id?: number;
  session_id: string;
  ts: string;
  kind: EventKind;
  text: string;
  metadata: Record<string, unknown>;
  sequence: number;
  // Set by the client on an event merged from several: the lowest raw sequence in it,
  // where `sequence` is the latest.
  first_sequence?: number;
}

export interface BackendPermissionMode {
  id: string;
  label: string;
  description?: string | null;
  requires_session_restart?: boolean;
}

// Redacted account/config-profile metadata. Never carries the config-dir path,
// expected account key, or transcript policy.
export interface AccountProfile {
  id: string;
  label: string;
  config_dir_key: string;
  // The usage provider new sessions on the profile default to.
  usage_provider?: string | null;
}

export interface BackendSlashCommand {
  name: string;
  description?: string | null;
}

export type CompletionDispatch =
  | "frontend_control"
  | "plain_text"
  | "backend_command"
  | "structured_skill";

export interface CommandCompletion {
  id: string;
  trigger: string;
  replacement: string;
  name: string;
  description?: string | null;
  kind: string;
  source: string;
  dispatch: CompletionDispatch;
  argument_hint?: string | null;
  metadata: Record<string, unknown>;
}

export interface SessionCompletionsResponse {
  completions: CommandCompletion[];
  refreshing: boolean;
}

export interface SessionCommandInvocation {
  completion_id: string;
  name: string;
  arguments: string;
  dispatch: CompletionDispatch;
  metadata: Record<string, unknown>;
}

// A session is an (agent, transport) pair. The backend splits the flat
// capability descriptor along that seam: agent-level fields (model source,
// permission modes, slash commands, fork/thread support) come from the
// AgentPlugin; transport-level fields (structured vs heuristic, resume,
// live terminal) come from the Transport. `BackendCapabilities` keeps the
// flat union for callers that only have a single descriptor.

export interface TransportCapabilities {
  is_structured: boolean;
  supports_resume: boolean;
  supports_reattach_after_exit: boolean;
  supports_terminate: boolean;
  supports_set_model_inline: boolean;
  supports_set_model_with_restart: boolean;
  supports_set_effort_inline: boolean;
  supports_set_effort_with_restart: boolean;
  supports_set_permission_mode_inline: boolean;
  supports_set_permission_mode_with_restart: boolean;
  settings_change_interrupts_turn: boolean;
  live_terminal: boolean;
  has_terminal_pane: boolean;
  terminal_interactive: boolean;
  terminal_key_injection: boolean;
  terminal_resizable: boolean;
  supports_shell_commands: boolean;
  // The transport can switch back to the chosen model without restarting the agent; it may still
  // refuse. Absent from older backends.
  supports_switch_back_in_place?: boolean;
  is_fallback_for_managed_launch: boolean;
}

export interface AgentCapabilities {
  model_source: "static" | "live_rpc" | "none";
  permission_modes: BackendPermissionMode[];
  effort_levels: string[];
  slash_commands: BackendSlashCommand[];
  approval_decisions: string[];
  supports_thread_discovery: boolean;
  supports_thread_import: boolean;
  supports_thread_import_model: boolean;
  supports_thread_delete: boolean;
  supports_fork: boolean;
  supports_plan_approval: boolean;
  supports_approval_note: boolean;
  supports_attachments: boolean;
  supports_custom_cli_args: boolean;
  supports_config_overrides: boolean;
  supports_slash_compact: boolean;
  // Whether a terminal (tmux) launch carries the model / the effort. Absent
  // from older backends, which the launch form reads as true.
  supports_terminal_launch_model?: boolean;
  supports_terminal_launch_effort?: boolean;
  cli_binary?: string | null;
  target_aliases: string[];
  badges: Record<string, string>;
}

export interface BackendCapabilities {
  is_structured: boolean;
  supports_resume: boolean;
  supports_terminate: boolean;
  supports_set_model_inline: boolean;
  supports_set_model_with_restart: boolean;
  supports_set_effort_inline: boolean;
  supports_set_effort_with_restart: boolean;
  supports_set_permission_mode_inline: boolean;
  supports_set_permission_mode_with_restart: boolean;
  settings_change_interrupts_turn: boolean;
  live_terminal: boolean;
  has_terminal_pane: boolean;
  terminal_interactive: boolean;
  terminal_key_injection: boolean;
  terminal_resizable: boolean;
  supports_shell_commands: boolean;
  supports_switch_back_in_place?: boolean;
  supports_thread_discovery: boolean;
  supports_thread_import: boolean;
  supports_thread_import_model: boolean;
  supports_thread_delete: boolean;
  supports_fork: boolean;
  supports_plan_approval: boolean;
  supports_slash_compact: boolean;
  supports_approval_note: boolean;
  supports_attachments: boolean;
  supports_custom_cli_args: boolean;
  supports_config_overrides: boolean;
  supports_reattach_after_exit: boolean;
  model_source: "static" | "live_rpc" | "none";
  approval_decisions: string[];
  effort_levels: string[];
  permission_modes: BackendPermissionMode[];
  slash_commands: BackendSlashCommand[];
  cli_binary?: string | null;
  target_aliases: string[];
  is_fallback_for_managed_launch: boolean;
}

export interface BackendDescriptor {
  id: Backend;
  transport_id: SessionTransport;
  // Every transport this agent can be driven over (its native one plus any
  // folded-in alternatives such as `claude_tty` or the generic `tmux` pane).
  // The launch picker offers these and defaults to `default_transport`.
  supported_transports: SessionTransport[];
  default_transport: SessionTransport;
  label: string;
  badges: Record<string, string>;
  default_launch_env?: Record<string, string>;
  // Redacted account/config profiles this agent hosts (claude_code, codex);
  // empty for backends that don't. Target-merged variants live on `/api/me`.
  account_profiles?: AccountProfile[];
  // The flat union, kept for back-compat; prefer composing `agent_capabilities`
  // with `transport_capabilities` via `capsFor()` for an (agent, transport) pair.
  capabilities: BackendCapabilities;
  agent_capabilities: AgentCapabilities;
  transport_capabilities: TransportCapabilities;
}

export interface AssistantSummary {
  session_id: string;
  backend: Backend;
  // Transport the assistant runs over (Chat / Emulated / Terminal); lets the
  // UI label it and preselect it in the settings popover.
  transport: SessionTransport;
  native_thread_id: string | null;
  account_profile_id: string | null;
  account_profile_label: string | null;
  status: SessionStatus;
  // Whether the backend can revive the thread after it exits — drives the
  // choice between offering Reattach and only Clear context.
  supports_reattach: boolean;
}

export interface AssistantResetRequest extends UsageSourceFields {
  backend?: Backend;
  transport?: SessionTransport | null;
  account_profile_id?: string | null;
  model?: string | null;
  effort?: string | null;
  permission_mode?: string | null;
}

export interface AssistantAttachRequest extends UsageSourceFields {
  backend: Backend;
  thread_id: string;
  launch_target_id?: string | null;
  account_profile_id?: string | null;
}

export interface ServerInfo {
  id: string;
  name: string;
  version: string;
}

export interface ServerRef {
  id: string;
  name: string;
}

// What a way of a link allows beyond listing sessions and sending them messages.
export interface LinkGrants {
  // Read conversations.
  read: boolean;
  // Reopen an ended session by sending it a message.
  reopen: boolean;
}

export interface IncomingWay extends LinkGrants {
  since: string;
  used_at: string | null;
}

export interface OutgoingWay extends IncomingWay {
  address: string;
}

// One linked server, as `GET /api/links` says it. `outgoing` is this server's way to it and
// `incoming` its way to this server.
export interface LinkView {
  server_id: string;
  name: string;
  outgoing: OutgoingWay | null;
  incoming: IncomingWay | null;
  // The other server ended the link.
  ended_at: string | null;
  // A linking whose answer is not in.
  unfinished: boolean;
  // The other server has not heard of an ending made here.
  unheard: boolean;
  // Messages from it that wait in this server's queues.
  waiting: number;
}

export interface LinksResponse {
  server: ServerRef;
  links: LinkView[];
}

// Who a message from a linked server is from.
export interface PeerSender {
  server_id: string;
  server_name: string;
  // Absent where no session sent it.
  session_id?: string | null;
  session_title?: string | null;
}

export interface MeResponse {
  authenticated: boolean;
  default_backend: Backend;
  default_cwd: string;
  launch_targets: LaunchTargetSummary[];
  backends?: BackendDescriptor[];
  assistant?: AssistantSummary | null;
  session_presets?: SessionPresetSummary[];
  default_preset_id?: string | null;
  // Master telemetry opt-in. When false (or absent), the dashboard entry point
  // is hidden and the /telemetry page renders its disabled state.
  telemetry_enabled?: boolean;
  usage_provider_options?: UsageProviderOption[];
}

// Full preset spec (with launch_env values); returned only from the
// include_secret_values single-preset fetch and used to hydrate the form.
// cwd, title, and launch_target_id are intentionally absent — they are
// per-launch specifics, not reusable launch defaults, so the launch surfaces
// always supply them directly.
export interface SessionPresetSpec {
  backend?: Backend | null;
  launch_mode?: LaunchMode | null;
  transport?: SessionTransport | null;
  args?: string[];
  config_overrides?: string[];
  launch_env?: Record<string, string>;
  permission_mode?: string | null;
  model?: string | null;
  effort?: string | null;
  tags?: Record<string, string>;
  account_profile_id?: string | null;
  usage_limit_source?: UsageLimitSource | null;
  usage_provider_id?: string | null;
  usage_provider_account_key?: string | null;
}

// Redacted spec used on list / bootstrap surfaces: env values are omitted,
// only the keys are exposed.
export interface SessionPresetSpecSummary {
  backend?: Backend | null;
  launch_mode?: LaunchMode | null;
  transport?: SessionTransport | null;
  args?: string[];
  config_overrides?: string[];
  launch_env_keys?: string[];
  permission_mode?: string | null;
  model?: string | null;
  effort?: string | null;
  tags?: Record<string, string>;
  account_profile_id?: string | null;
  usage_limit_source?: UsageLimitSource | null;
  usage_provider_id?: string | null;
  usage_provider_account_key?: string | null;
}

export interface SessionPresetSummary {
  id: string;
  name: string;
  description?: string | null;
  spec: SessionPresetSpecSummary;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface SessionPreset {
  id: string;
  name: string;
  description?: string | null;
  spec: SessionPresetSpec;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface SessionPresetWriteRequest {
  name?: string;
  description?: string | null;
  spec?: SessionPresetSpec;
  is_default?: boolean;
}

// GET /api/sessions/{id}/launch-settings — a session's restart-applied launch
// settings (env redacted to keys). Drives the running-session profile switch.
export interface SessionLaunchSettings {
  backend: Backend;
  transport: SessionTransport;
  launch_target_id?: string | null;
  account_profile_id?: string | null;
  account_profile_label?: string | null;
  account_profiles: AccountProfile[];
  args: string[];
  config_overrides: string[];
  launch_env_keys: string[];
  // Keys the client must never edit or remove: runtime-owned
  // (WAYPOINT_SESSION_ID) plus the profile-owned config-dir key while a
  // profile is selected. Metadata only — the runtime validates every patch.
  protected_launch_env_keys: string[];
  // The agent's config-dir env var (CLAUDE_CONFIG_DIR / CODEX_HOME) or null,
  // so the client can hide the profile-owned key for the staged profile.
  config_dir_env_var?: string | null;
  supports_custom_args: boolean;
  supports_config_overrides: boolean;
  supports_account_profile_with_restart: boolean;
  // True only when the (agent, transport) can restart-and-resume AND Waypoint
  // owns the process (false for a bare attached tmux pane).
  supports_launch_settings_with_restart: boolean;
  // Interfaces the session may switch to (current transport first, then safe
  // targets). Empty when switching isn't offered. The server is authoritative;
  // the catalog supplies only labels.
  transport_options: TransportSettingsOption[];
  supports_transport_switch_with_restart: boolean;
  // Whether applying a change requires restarting the session (true in phase 1).
  requires_restart: boolean;
}

// One interface a session may switch to, with the restart-scoped launch
// capabilities of the resulting (agent, transport) pair.
export interface TransportSettingsOption {
  id: SessionTransport;
  supports_launch_settings_with_restart: boolean;
  supports_account_profile_with_restart: boolean;
  supports_custom_args: boolean;
  supports_config_overrides: boolean;
}

// A usage limit source named along with a change. Without one the server settles it.
export interface UsageSourceFields {
  usage_limit_source?: UsageLimitSource;
  usage_provider_id?: string | null;
  usage_provider_account_key?: string | null;
}

// PATCH body for the same endpoint. An omitted field is left unchanged, except that a profile change
// can change the usage limit source. `restart` must be true to switch a running session (phase 1).
export interface LaunchSettingsUpdate extends UsageSourceFields {
  // When set and different from the current transport, restart the session onto
  // the selected interface, keeping its native thread.
  transport?: SessionTransport;
  account_profile_id?: string | null;
  args?: string[];
  config_overrides?: string[];
  env_set?: Record<string, string>;
  env_unset?: string[];
  restart: boolean;
}

export interface EventsPage {
  events: EventRecord[];
  has_more: boolean;
  // The session's latest todo/task snapshot, sent only for the tail page so
  // the task dock survives a todo update that predates the loaded window.
  latest_todo: EventRecord | null;
  // Every open AskUserQuestion of the session, sent only for the tail page.
  pending_questions: PendingQuestionsSnapshot | null;
}

export type PendingQuestionAvailability = "actionable" | "starting" | "unavailable";

export interface PendingQuestion {
  tool_use_id: string;
  event: EventRecord;
  availability: PendingQuestionAvailability;
}

// Open questions oldest first. Snapshots order by (as_of_sequence, revision);
// the revision bumps when availability changes without a new event.
export interface PendingQuestionsSnapshot {
  questions: PendingQuestion[];
  as_of_sequence: number;
  revision: number;
}

export type PendingAskAvailability = PendingQuestionAvailability;

export interface PendingAskOption {
  // The answer value, verbatim. `recommended` reflects a trailing
  // "(Recommended)" marker in the label.
  label: string;
  description: string | null;
  recommended: boolean;
}

export interface PendingAskPrompt {
  question: string;
  header: string | null;
  multi_select: boolean;
  options: PendingAskOption[];
  // Only a listed option answers it, so no free-text answer is offered.
  options_only?: boolean;
}

// Answered with POST /api/sessions/{id}/answer-question or .../cancel-question.
export interface PendingAskQuestion {
  tool_use_id: string;
  questions: PendingAskPrompt[];
}

// Answered with POST /api/sessions/{id}/approve.
export interface PendingAskApproval {
  approval_id: string;
  tool_name: string | null;
  // Long string values are cut to 2,000 characters plus an ellipsis.
  tool_input: Record<string, unknown> | null;
  tool_input_truncated: boolean;
  decisions: string[];
  supports_note: boolean;
  // Whether the call shown is confirmed as what a reply answers; null when its
  // transport's always are.
  call_verified?: boolean | null;
  // The agent's description of the call.
  summary?: string | null;
  // What the agent's prompt says besides the call, such as why it asks.
  dialog_notes?: string[] | null;
}

// `approve` answers through /approve with approval_id = plan_id; `approve_plan`
// through /approve-plan with plan_item_id = plan_id.
export interface PendingAskPlan {
  plan_id: string;
  text: string;
  decisions: string[];
  supports_note: boolean;
  resolve_via: "approve" | "approve_plan";
  // Whether the call shown is confirmed as what a reply answers; null when its
  // transport's always are.
  call_verified?: boolean | null;
}

export interface PendingAskBase {
  id: string;
  session_id: string;
  session_title: string;
  session_backend: string;
  spawner_session_id: string | null;
  created_at: string;
  sequence: number;
  availability: PendingAskAvailability;
  title: string;
  body: string | null;
}

export interface PendingQuestionAsk extends PendingAskBase {
  kind: "question";
  question: PendingAskQuestion;
}

export interface PendingApprovalAsk extends PendingAskBase {
  kind: "approval";
  approval: PendingAskApproval;
}

export interface PendingPlanAsk extends PendingAskBase {
  kind: "plan_approval";
  plan: PendingAskPlan;
}

// One request waiting on the human; narrow on `kind` to reach its payload.
export type PendingAsk = PendingQuestionAsk | PendingApprovalAsk | PendingPlanAsk;

// GET /api/pending-asks and the `pending_asks` frame on /ws/sessions: every
// pending ask across live sessions, oldest first (docs/pending_asks.md).
export interface PendingAsksSnapshot {
  epoch: string;
  revision: number;
  items: PendingAsk[];
}

export interface LaunchTargetSummary {
  id: string;
  name: string;
  kind: "ssh";
  supported_backends: Backend[];
  default_backend: Backend;
  default_cwd?: string | null;
  auth?: "key" | "password";
  connected?: boolean;
  default_launch_env_by_backend?: Record<Backend, Record<string, string>>;
  // Target-merged account profiles keyed by agent backend id; only backends
  // that host profiles appear.
  account_profiles_by_backend?: Record<Backend, AccountProfile[]>;
}

export type ScheduleStatus = "pending" | "launched" | "cancelled" | "failed";

export interface ScheduledSession {
  id: string;
  backend: Backend;
  cwd: string;
  launch_target_id?: string | null;
  launch_mode: LaunchMode;
  transport?: SessionTransport | null;
  title?: string | null;
  args: string[];
  config_overrides?: string[];
  initial_prompt?: string | null;
  permission_mode?: string | null;
  model?: string | null;
  effort?: string | null;
  scheduled_at: string;
  created_at: string;
  status: ScheduleStatus;
  session_id?: string | null;
  failure_reason?: string | null;
  account_profile_id?: string | null;
  account_profile_label?: string | null;
  // Recurrence: cron + timezone mark a recurring definition (both null =
  // one-time). scheduled_at is always the next run; last_run_* carry the most
  // recent occurrence's outcome.
  cron?: string | null;
  timezone?: string | null;
  last_run_at?: string | null;
  last_run_status?: string | null;
  last_failure_reason?: string | null;
}

// Variables a launch copies from an existing session, whose values never reach
// the browser: only the keys travel. Values in `launch_env` win.
export interface LaunchEnvInheritance {
  session_id: string;
  keys: string[];
}

// The body of `POST /api/sessions`.
export interface SessionCreateRequest {
  backend: Backend;
  cwd: string;
  title: string | null;
  launch_target_id: string | null;
  source_mode: "managed";
  transport: SessionTransport | null;
  model: string | null;
  effort: string | null;
  permission_mode: string | null;
  account_profile_id: string | null;
  // Omitted when none was chosen: the server applies the account profile's default.
  usage_limit_source?: UsageLimitSource;
  usage_provider_id?: string | null;
  usage_provider_account_key?: string | null;
  args: string[];
  config_overrides: string[];
  launch_env: Record<string, string>;
  inherit_launch_env?: LaunchEnvInheritance;
  // Provenance. The server also fills from the preset what the request omits:
  // tags, launch mode, and a usage limit source nobody chose.
  preset_id: string | null;
}

export interface ScheduleCreateRequest {
  backend: Backend;
  cwd: string;
  launch_target_id?: string | null;
  launch_mode?: LaunchMode;
  // Pins the transport the scheduled session is driven over; an explicit
  // transport supersedes launch_mode when the schedule fires.
  transport?: SessionTransport | null;
  title?: string | null;
  args?: string[];
  config_overrides?: string[];
  launch_env?: Record<string, string>;
  // Copied when the schedule is created.
  inherit_launch_env?: LaunchEnvInheritance;
  initial_prompt?: string | null;
  permission_mode?: string | null;
  model?: string | null;
  effort?: string | null;
  delay_seconds?: number | null;
  scheduled_at?: string | null;
  // Recurring timing — mutually exclusive with delay_seconds/scheduled_at,
  // enforced server-side. start_at is the recurrence's wall-clock start.
  cron?: string | null;
  timezone?: string | null;
  start_at?: string | null;
  // Stamped onto the scheduled record. The server fills only what the request
  // omits, which here is a usage limit source nobody chose.
  preset_id?: string | null;
  account_profile_id?: string | null;
  usage_limit_source?: UsageLimitSource;
  usage_provider_id?: string | null;
  usage_provider_account_key?: string | null;
}

export interface BackendModelOption {
  id: string;
  label: string;
  description?: string | null;
  is_default?: boolean;
  hidden?: boolean;
  // Three-state: null = efforts unknown (offer the agent's full vocabulary),
  // [] = no effort knob, list = the accepted set.
  supported_efforts?: string[] | null;
  default_effort?: string | null;
  // Other ids that pick this same model, such as a saved `opus[1m]` for `opus`.
  equivalent_ids?: string[];
}

export interface BackendModelListResponse {
  backend: Backend;
  models: BackendModelOption[];
  default_model_id?: string | null;
  default_model_label?: string | null;
  default_effort?: string | null;
  supports_free_text?: boolean;
  // The agent's full effort vocabulary; offered as the effort options when a
  // selected model's supported_efforts is null (unknown).
  effort_levels?: string[];
}

export interface BoardEntry {
  id: number;
  channel: string;
  author_session_id?: string | null;
  key?: string | null;
  text: string;
  metadata: Record<string, unknown>;
  created_at: string;
  edited_at?: string | null;
}

export interface BoardChannel {
  channel: string;
  entry_count: number;
  last_created_at: string;
}

// ─── Waypoint Manager ───
// The 13 states of a ticket in the manager state machine. Awaiting-human:
// spec_review, blocked, review_requested. Terminal: merged, deferred, abandoned.
export type ManagerTicketState =
  | "intake"
  | "triaged"
  | "spec_pending"
  | "spec_review"
  | "ready"
  | "delegated"
  | "building"
  | "blocked"
  | "review_requested"
  | "revising"
  | "merged"
  | "deferred"
  | "abandoned";

export type ManagerTicketScale = "trivial" | "substantial";

export interface ManagerTicket {
  id: string;
  manager_id: string;
  title: string;
  priority: string;
  kind?: string | null;
  scale?: ManagerTicketScale | null;
  state: ManagerTicketState;
  footprint: string[];
  is_partial: boolean;
  spec_ref?: string | null;
  intended_lead_title?: string | null;
  lead_session_id?: string | null;
  branch?: string | null;
  pr_url?: string | null;
  inbox_item_id?: string | null;
  attempts: number;
  lead_restarts: number;
  deps: string[];
  awaiting_since?: string | null;
  created_at: string;
  updated_at: string;
  version: number;
}

export interface ManagerTreeState {
  free: boolean;
  held_by?: string | null;
}

export interface ManagerRenderContext {
  templates_dir: string;
  tickets_channel: string;
  ticket_channel_prefix: string;
}

export interface ManagerConfig {
  id: string;
  project: string;
  repo_dir: string;
  trunk: string;
  priority_levels: string[];
  owner_session_id?: string | null;
  render_context?: ManagerRenderContext | null;
}

export interface ManagerStateResponse {
  config?: ManagerConfig | null;
  tree: ManagerTreeState;
  tickets: ManagerTicket[];
}

// One entry per initialized manager, for the board's per-project switcher.
export interface ManagerSummary {
  id: string;
  project: string;
  repo_dir: string;
  owner_session_id?: string | null;
  ticket_count: number;
  attention_count: number;
}

// Board ticket-list query contract (paged, filtered, sorted).
export type ManagerTicketSort = "updated_at" | "created_at" | "priority" | "id";
export type ManagerTicketSortDirection = "asc" | "desc";

export interface ManagerTicketListQuery {
  q: string;
  state: ManagerTicketState[];
  priority: string[];
  scale: ManagerTicketScale[];
  sort: ManagerTicketSort;
  direction: ManagerTicketSortDirection;
}

// Aggregates over the entire matching result, independent of the current page —
// lets the board show a lane's true size before all its cards have loaded.
export interface ManagerTicketSummary {
  total: number;
  lanes: Record<string, number>;
  awaiting_count: number;
  in_flight_count: number;
  blocked_count: number;
  merged_count: number;
}

export interface ManagerTicketPage {
  tickets: ManagerTicket[];
  next_cursor: string | null;
  summary: ManagerTicketSummary;
}

export type MessageScheduleStatus = "pending" | "sent" | "cancelled" | "failed";

export interface MessageSchedule {
  id: string;
  session_id: string;
  text: string;
  submit: boolean;
  command?: SessionCommandInvocation | null;
  items?: unknown[] | null;
  attachments?: string[] | null;
  scheduled_at?: string | null;
  status: MessageScheduleStatus;
  created_at: string;
  failure_reason?: string | null;
  // Delivery trigger. For "idle", scheduled_at is the enqueue time until a
  // delivery sets it; a pending one renders "When idle", never a countdown.
  trigger?: "time" | "idle";
  idle_batch?: number | null;
  wait_for_idle_transition?: boolean;
  // Recurrence — see ScheduledSession.
  cron?: string | null;
  timezone?: string | null;
  last_run_at?: string | null;
  last_run_status?: string | null;
  last_failure_reason?: string | null;
}

export interface SessionEnvelope {
  type:
    | "session_list_update"
    | "event"
    | "session_state"
    | "auth_revoked"
    | "schedule_list_update"
    | "board_update"
    | "clipboard_copy"
    | "side_question"
    | "held_messages"
    | "pending_questions"
    | "pending_asks"
    | "inbox_update"
    | "telemetry_update"
    | "nl_insight_status";
  payload: Record<string, unknown>;
}

export type HeldMessageOrigin = "agent" | "schedule" | "wake";

export type HeldReason = "focus" | "dialog" | "idle" | "restore" | "unsent";

// A delivery a session is holding. Mirrors backend schemas.HeldMessageRecord.
export interface HeldMessage {
  id: string;
  session_id: string;
  origin: HeldMessageOrigin;
  sender_session_id?: string | null;
  sender_title?: string | null;
  // Set on a message from a linked server.
  peer_sender?: PeerSender | null;
  // `text` is a shell command to run.
  shell?: boolean;
  text: string;
  attachments: string[];
  created_at: string;
  hold_reason: HeldReason;
}

export type SideQuestionStatus = "pending" | "answered" | "error";

// An ephemeral /btw side-question. Mirrors backend schemas.SideQuestion. The
// `side_question` envelope carries either an upsert ({ side_question })
// or a removal ({ removed_id }).
export interface SideQuestion {
  id: string;
  question: string;
  status: SideQuestionStatus;
  answer?: string | null;
  error?: string | null;
  fork_thread_id?: string | null;
  attempts: number;
  resumed: boolean;
  created_at: string;
}

// Lead-initiated human-checkpoint inbox. Field names mirror the wire
// (snake_case), like the rest of the API surface.
export type InboxStatus = "open" | "resolved";
export type InboxBlockType = "markdown" | "attachment" | "question" | "approval";

export interface InboxAttachmentRef {
  session_id: string;
  attachment_id: string;
  // Denormalized by the backend at post/submit time so the ref renders without
  // a per-session lookup; null for an unresolvable ref (or legacy rows). A
  // picture's size is its pixels as displayed, absent where unknown.
  filename?: string | null;
  kind?: AttachmentKind | null;
  width?: number | null;
  height?: number | null;
}

export interface InboxReply {
  notes: string | null;
  attachments: InboxAttachmentRef[];
  created_at: string;
}

export interface InboxQuestionAnswer {
  selected: string[];
  other: string | null;
}

export interface InboxApprovalAnswer {
  decision: string;
}

export interface InboxQuestionOption {
  label: string;
  description?: string | null;
}

interface InboxBlockBase {
  id: string;
  reply: InboxReply | null;
}

export interface InboxMarkdownBlock extends InboxBlockBase {
  type: "markdown";
  text: string;
}

export interface InboxAttachmentBlock extends InboxBlockBase {
  type: "attachment";
  ref: InboxAttachmentRef;
}

export interface InboxQuestionBlock extends InboxBlockBase {
  type: "question";
  header: string | null;
  question: string;
  options: InboxQuestionOption[];
  multi: boolean;
  required: boolean;
  answer: InboxQuestionAnswer | null;
  answered_at: string | null;
}

export interface InboxApprovalBlock extends InboxBlockBase {
  type: "approval";
  prompt: string;
  options: string[];
  required: boolean;
  answer: InboxApprovalAnswer | null;
  answered_at: string | null;
}

export type InboxBlock =
  | InboxMarkdownBlock
  | InboxAttachmentBlock
  | InboxQuestionBlock
  | InboxApprovalBlock;

export interface InboxItem {
  id: string;
  from_session_id: string;
  from_label: string | null;
  subject: string;
  status: InboxStatus;
  read_at: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  blocks: InboxBlock[];
}

// ── Telemetry (mirrors backend/src/waypoint/telemetry/{facts,api_models}.py —
// CONTRACT.md §4). Every response echoes the range/filters it was resolved
// against, so the client renders the server's interpretation, never its own.

export type TelemetryFactKind =
  | "session_lifecycle"
  | "turn"
  | "tool_call"
  | "context_snapshot"
  | "limit_snapshot";

export type LifecycleTransition =
  | "created"
  | "starting"
  | "running"
  | "idle"
  | "waiting"
  | "interrupted"
  | "exited"
  | "error";

export type TurnKind = "user" | "agent";

export type ToolOutcome =
  | "succeeded"
  | "failed"
  | "cancelled"
  | "timed_out"
  | "unknown";

export type TelemetryParentScope = "all" | "top_level" | "children";

export interface TelemetryRange {
  start: string;
  end: string;
  tz: string;
  // Host-tz UTC offset (integer minutes east of UTC) at the range instant, so
  // the client can render the host's calendar days without knowing its IANA
  // zone. Optional: older payloads omit it and the client falls back to the
  // browser tz.
  utc_offset_minutes?: number;
}

export interface TelemetryFilter {
  backends: string[];
  models: string[];
  repos: string[];
  tags: string[];
  sources: string[];
  transports: string[];
  parent_scope: TelemetryParentScope;
  parent_session_id: string | null;
  include_descendants: boolean;
}

export type TokenCoverage = "entire" | "tracked_since" | "partial";
export type TokenGroupBy = "time" | "backend" | "model" | "repo" | "session";
export type InsightType =
  | "near_limit"
  | "context_pressure"
  | "token_volume_change"
  | "orphan_data"
  | "redundant_logs"
  | "database_vacuum";
export type InsightSeverity = "info" | "warning" | "critical";

export interface TokenTotals {
  totals: Record<string, number>;
  // New-work total (fresh input + cache write + output + reasoning) — cache
  // reads are excluded; see `cached_read_tokens`.
  display_total: number | null;
  // Standalone cache-read total (repeated prior context), not part of
  // `display_total`.
  cached_read_tokens: number;
  safe_total: boolean;
  coverage: TokenCoverage;
  meter_coverage_percent: number | null;
}

export interface SessionCounts {
  created: number;
  exited: number;
  interrupted: number;
  error: number;
  active_now: number;
}

export interface TurnCounts {
  user: number;
  agent: number;
}

export interface ContextSnapshotView {
  session_id: string;
  used: number;
  window: number | null;
  percent: number | null;
  stale: boolean;
  updated_at: string;
}

export interface LimitSnapshotView {
  backend: string;
  account_key: string;
  // Only populated when the server's `telemetry_local_labels` setting is on
  // (default off); `account_key` is always a pseudonym, never a raw email/org.
  account_label: string | null;
  // The user-chosen local profile name ("nus") or "Default" for a no-profile
  // session — never the raw OAuth email/org, so it's shown by default (unlike
  // `account_label` above, which needs local labels on).
  profile_label: string | null;
  window_id: string;
  label: string | null;
  used_percent: number;
  resets_at: string | null;
  stale: boolean;
  updated_at: string;
}

export interface TelemetryAlerts {
  context: ContextSnapshotView[];
  limits: LimitSnapshotView[];
}

export interface TelemetryOverview {
  range: TelemetryRange;
  filters_echo: TelemetryFilter;
  tokens: TokenTotals;
  sessions: SessionCounts;
  turns: TurnCounts;
  tool_calls: number;
  alerts: TelemetryAlerts;
  limit_card_hidden: boolean;
  limit_card_hidden_reason: string | null;
}

export interface TokenSeriesPoint {
  bucket_start: string;
  totals: Record<string, number>;
  display_total: number | null;
}

export interface TokenGroup {
  key: string;
  label: string;
  totals: Record<string, number>;
  // See `TokenTotals.display_total` — excludes cache_read.
  display_total: number | null;
  // See `TokenTotals.cached_read_tokens`.
  cached_read_tokens: number;
  coverage: TokenCoverage;
}

export interface TelemetryTokens {
  range: TelemetryRange;
  filters_echo: TelemetryFilter;
  series: TokenSeriesPoint[];
  group_by: TokenGroupBy;
  groups: TokenGroup[];
}

export interface ActivityDaily {
  day: string;
  user_turns: number;
  agent_turns: number;
  tool_calls: number;
  sessions_created: number;
}

export interface ActivityHeatmapCell {
  dow: number;
  hour: number;
  count: number;
}

export interface TelemetryActivity {
  range: TelemetryRange;
  filters_echo: TelemetryFilter;
  daily: ActivityDaily[];
  heatmap: ActivityHeatmapCell[];
}

export interface ContextSeriesPoint {
  bucket_start: string;
  peak_percent: number | null;
}

export interface TelemetryHealthContext {
  current: ContextSnapshotView[];
  series: ContextSeriesPoint[];
}

export interface LimitSeriesPoint {
  bucket_start: string;
  used_percent: number | null;
}

export interface LimitSeries {
  backend: string;
  account_key: string;
  // See `LimitSnapshotView.account_label` — same local-labels gate.
  account_label: string | null;
  // See `LimitSnapshotView.profile_label` — always shown, no gate.
  profile_label: string | null;
  window_id: string;
  label: string | null;
  points: LimitSeriesPoint[];
}

export interface TelemetryHealthLimits {
  current: LimitSnapshotView[];
  series: LimitSeries[];
  hidden: boolean;
  hidden_reason: string | null;
}

export interface TelemetryHealth {
  range: TelemetryRange;
  filters_echo: TelemetryFilter;
  context: TelemetryHealthContext;
  limits: TelemetryHealthLimits;
}

export interface DrilldownItem {
  session_id: string;
  // False for external usage-provider rows: session_id is an opaque provenance
  // key, not a real session, so the row must not link to /session/<id>.
  session_attributable?: boolean;
  kind: TelemetryFactKind;
  fact_id: string;
  occurred_at: string;
  label: string;
  backend?: string | null;
  model?: string | null;
  repo_name?: string | null;
  transition?: string | null;
  turn_kind?: string | null;
  tool_name?: string | null;
  tool_category?: string | null;
  outcome?: string | null;
  duration_ms?: number | null;
  used_tokens?: number | null;
  window_tokens?: number | null;
  occupancy_percent?: number | null;
  account_key?: string | null;
  window_id?: string | null;
  used_percent?: number | null;
}

export interface TelemetryDrilldown {
  range: TelemetryRange;
  filters_echo: TelemetryFilter;
  items: DrilldownItem[];
  page: number;
  page_size: number;
  total: number;
}

export interface InsightClickThrough {
  endpoint: string;
  params: Record<string, unknown>;
}

export interface Insight {
  signature: string;
  type: InsightType;
  statement: string;
  metrics: Record<string, unknown>;
  range: TelemetryRange;
  filters: TelemetryFilter;
  click_through: InsightClickThrough;
  severity: InsightSeverity;
  // Instance-health insights add an observation time and a safety note; usage
  // insights leave both null.
  observed_at?: string | null;
  safety_note?: string | null;
}

export interface TelemetryInsightsResponse {
  insights: Insight[];
}

export interface InsightDismissResponse {
  signature: string;
  dismissed: boolean;
}

export interface TelemetryCoverageInfo {
  backfill_done: boolean;
  backfill_through: string | null;
}

export interface TelemetrySettingsResponse {
  retention_days_facts: number;
  retention_months_rollups: number;
  coverage: TelemetryCoverageInfo;
  privacy_statement: string;
  external_export: boolean;
  content_capture: boolean;
  nl_enabled: boolean;
}

export interface TelemetryDeleteCounts {
  facts: number;
  rollups: number;
}

export interface TelemetryDeleteResponse {
  removed: TelemetryDeleteCounts;
  transcripts_unaffected: boolean;
}

// ── NL insight (PR-NL — mirrors backend/src/waypoint/telemetry/nl.py) ─────
// Opt-in AI summarizer over the deterministic aggregates. Never itself a
// measured outcome — every claim links back to the aggregate that produced it.

export interface NLInsightEvidence {
  statement: string;
  metric: string;
  value: string;
  click_through: Record<string, unknown>;
}

export type NLConfidence = "low" | "medium" | "high";

export interface NLInstanceBullet {
  text: string;
  template_id: string;
  evidence: NLInsightEvidence[];
}

export interface NLInsight {
  prose: string;
  evidence: NLInsightEvidence[];
  range: TelemetryRange;
  filters: TelemetryFilter;
  confidence: NLConfidence | string;
  generated_at: string;
  source_backend: string;
  source_model: string | null;
  disclaimer: string;
  // Server-rendered instance health/capacity claims (never free-form prose).
  instance_bullets?: NLInstanceBullet[];
}

// Server-owned regeneration lifecycle (CONTRACT-NL.md §5). Lets any client —
// including one that did not initiate the run — reflect "Regenerating…"/failed.
export type NLGenerationState = "idle" | "generating" | "failed";

export interface NLGenerationStatus {
  status: NLGenerationState;
  generation_id: string | null;
  requested_at: string | null;
  range: TelemetryRange | null;
  filters: TelemetryFilter | null;
  error: string | null;
  settled_at: string | null;
}

// GET /api/telemetry/nl-insight — the latest stored digest, its freshness,
// whether the feature is available at all, and the current regeneration status
// (CONTRACT-NL.md §4/§5).
export interface NLInsightResponse {
  available: boolean;
  insight: NLInsight | null;
  // Whether the stored digest is still within the configured digest interval.
  fresh: boolean;
  generation: NLGenerationStatus;
}

// POST /api/telemetry/nl-insight — 202 ack: the run is detached. `coalesced`
// when the trigger matched an in-flight run; `requested_range_differs` when a
// run over a different range/filters is already active (reject-with-reason).
export interface NLGenerateAck {
  generation: NLGenerationStatus;
  coalesced: boolean;
  requested_range_differs: boolean;
}

// ── Instance health & capacity (mirrors telemetry/instance) ───────────────

export type InstanceStorageCategory =
  | "database"
  | "sqlite_companions"
  | "live_sessions"
  | "orphan_sessions"
  | "attachments"
  | "unclassified";

export type InstanceDataQuality = "complete" | "partial" | "unavailable";

export interface CategoryFootprint {
  category: InstanceStorageCategory;
  bytes: number;
  entry_count: number;
  partial: boolean;
  unavailable: boolean;
}

export interface StructuredLogBreakdown {
  tree: InstanceStorageCategory;
  bytes: number;
  count: number;
}

export interface RedundantLogCandidate {
  bytes: number;
  count: number;
  running_excluded_count: number;
  orphan_overlap_bytes: number;
  orphan_overlap_count: number;
}

export interface DatabaseReclaim {
  measured: boolean;
  page_size: number;
  page_count: number;
  freelist_count: number;
  free_bytes: number;
  free_percent: number;
}

export interface FilesystemSignal {
  measured: boolean;
  total_bytes: number;
  free_bytes: number;
}

export interface InstanceCounts {
  table_rows: Record<string, number>;
  table_bytes: Record<string, number>;
  events_by_kind: Record<string, number>;
  session_dir_count: number;
  orphan_dir_count: number;
  attachment_count: number;
}

export interface InstanceSnapshot {
  observed_at: string;
  tz: string;
  utc_offset_minutes: number;
  data_quality: InstanceDataQuality;
  categories: CategoryFootprint[];
  total_bytes: number;
  structured_logs: StructuredLogBreakdown[];
  redundant_logs: RedundantLogCandidate;
  database: DatabaseReclaim;
  filesystem: FilesystemSignal;
  counts: InstanceCounts;
  wal_bytes: number;
  notes: string[];
}

export interface InstanceHistoryPoint {
  day: string;
  tz: string;
  utc_offset_minutes: number;
  observed_at: string;
  data_quality: InstanceDataQuality;
  total_bytes: number;
  category_bytes: Record<string, number>;
}

export interface TelemetryInstance {
  snapshot: InstanceSnapshot;
  stale: boolean;
  stale_reason: string | null;
  age_seconds: number | null;
  refresh_due: boolean;
  insights: Insight[];
  history: InstanceHistoryPoint[];
  cli_note: string;
}
