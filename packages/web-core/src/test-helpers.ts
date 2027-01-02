import { buildCatalog, type BackendCatalog } from "./backends";
import type { AccountProfile, BackendDescriptor, EventKind, EventRecord, EventsPage, SessionRecord, UsageProviderOption } from "./types";

export function ev(
  sequence: number,
  kind: EventKind,
  text = "",
  metadata: Record<string, unknown> = {},
  extra: Partial<EventRecord> = {},
): EventRecord {
  return {
    id: sequence,
    session_id: "s1",
    ts: `2026-01-01T00:00:${String(sequence).padStart(2, "0")}Z`,
    kind,
    text,
    metadata,
    sequence,
    ...extra,
  };
}

export type EventWriter = (kind: EventKind, metadata?: Record<string, unknown>, text?: string, status?: string) => EventRecord;

// Events written in order: each takes the next sequence after `start` and a second.
export function eventWriter(start = 0): EventWriter {
  let sequence = start;
  return (kind, metadata = {}, text = "x", status = "running") => {
    sequence += 1;
    return ev(sequence, kind, text, { status, ...metadata }, { ts: new Date(Date.UTC(2026, 0, 1, 0, 0, sequence)).toISOString() });
  };
}

// A message, `calls` calls, a reply and the note that ends the turn: calls + 2 messages.
// `opening` writes what follows the message.
export function turnEvents(
  make: EventWriter,
  name: string,
  calls: number,
  end = "idle",
  opening: () => EventRecord[] = () => [],
): EventRecord[] {
  const events = [make("user_input", {}, name), ...opening()];
  for (let index = 0; index < calls; index += 1) {
    const metadata = { item_id: `${name}-${index}`, tool_name: "Bash" };
    events.push(make("tool_call", metadata), make("tool_result", metadata));
  }
  events.push(make("agent_output", { item_id: `${name}-reply` }, `${name} done`), make("system_note", {}, "turn over", end));
  return events;
}

export function eventsPage(events: EventRecord[], has_more = false): EventsPage {
  return { events, has_more, latest_todo: null, pending_questions: null };
}

export function todoMetadata(itemId: string): Record<string, unknown> {
  return { item_type: "todo_list", item_id: itemId, tool_name: "TodoWrite" };
}

// A backend the built-in lists do not know, on a structured transport.
export function structuredDescriptor(id: string): BackendDescriptor {
  return { id, transport_id: id, transport_capabilities: { is_structured: true } } as unknown as BackendDescriptor;
}

export function planMetadata(itemId: string, text = "the plan"): Record<string, unknown> {
  return { item_type: "plan", item_id: itemId, payload: { item: { text } } };
}

// A catalog shaped like the built-in agents: Claude Code (three interfaces,
// profiles, permission modes), Codex (no effort flag over tmux), OpenCode (no
// model or effort flag over tmux), and the tmux fallback.
export function launchCatalogDescriptors(): BackendDescriptor[] {
  const transportCaps = (structured: boolean, fallback = false) => ({
    is_structured: structured,
    is_fallback_for_managed_launch: fallback,
  });
  const agent = (
    id: string,
    label: string,
    transport: string,
    supported: string[],
    agentCaps: Record<string, unknown>,
    flat: Record<string, unknown> = {},
  ) =>
    ({
      id,
      label,
      transport_id: transport,
      supported_transports: supported,
      default_transport: supported[0],
      badges: {},
      default_launch_env: { [`${id.toUpperCase()}_HOME`]: `/home/${id}` },
      account_profiles: id === "claude_code" ? [{ id: "work", label: "Work" }] : [],
      agent_capabilities: {
        permission_modes: [],
        effort_levels: [],
        supports_thread_delete: false,
        supports_thread_import_model: false,
        supports_custom_cli_args: true,
        supports_config_overrides: false,
        ...flat,
        ...agentCaps,
      },
      transport_capabilities: transportCaps(true),
      capabilities: { supports_custom_cli_args: true, supports_config_overrides: false, ...flat },
    }) as unknown as BackendDescriptor;
  return [
    agent(
      "claude_code",
      "Claude Code",
      "claude_cli",
      ["claude_tty", "claude_cli", "tmux"],
      {
        permission_modes: [
          { id: "default", label: "Default" },
          { id: "auto", label: "Auto" },
        ],
        supports_thread_delete: true,
        supports_thread_import_model: true,
        supports_terminal_launch_model: true,
        supports_terminal_launch_effort: true,
      },
      { supports_thread_discovery: true },
    ),
    agent("claude_tty", "Claude TUI", "claude_tty", ["claude_tty"], {}),
    agent(
      "codex",
      "Codex",
      "codex_app_server",
      ["codex_app_server", "tmux"],
      {
        permission_modes: [
          { id: "default", label: "Default" },
          { id: "full_access", label: "Full Access" },
        ],
        supports_terminal_launch_effort: false,
      },
      { supports_config_overrides: true, supports_thread_discovery: true },
    ),
    agent(
      "opencode",
      "OpenCode",
      "opencode_http",
      ["opencode_http", "tmux"],
      { supports_terminal_launch_model: false, supports_terminal_launch_effort: false },
      { supports_thread_discovery: false },
    ),
    {
      ...agent("tmux", "Tmux", "tmux", ["tmux"], {}),
      transport_capabilities: transportCaps(false, true),
    } as BackendDescriptor,
  ];
}

// A Storage that counts its calls and can be made to fail.
export class MemoryStorage {
  readonly data = new Map<string, string>();
  reads = 0;
  writes = 0;
  failing = false;
  get length() {
    return this.data.size;
  }
  clear() {
    this.data.clear();
  }
  key(index: number) {
    return [...this.data.keys()][index] ?? null;
  }
  getItem(key: string) {
    if (this.failing) throw new Error("blocked");
    this.reads += 1;
    return this.data.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    if (this.failing) throw new Error("full");
    this.writes += 1;
    this.data.set(key, value);
  }
  removeItem(key: string) {
    if (this.failing) throw new Error("blocked");
    this.data.delete(key);
  }
}

// Two account profiles, `work` defaulting to the `lumid` usage provider.
export const USAGE_PROFILES = [
  { id: "work", label: "Work", config_dir_key: "K", usage_provider: "lumid" },
  { id: "home", label: "Home", config_dir_key: "K" },
] as AccountProfile[];

export function usageProviders(lumidAccounts: string[] = ["me"]): UsageProviderOption[] {
  const provider = (id: string, accounts: string[]) =>
    ({ id, label: id, accounts: accounts.map((key) => ({ account_key: key, account_label: key })) }) as UsageProviderOption;
  return [provider("lumid", lumidAccounts), provider("ocgo", ["go"])];
}

export const LUMID_SELECTION = { source: "usage_provider" as const, providerId: "lumid", accountKey: "me" };
export const OCGO_SELECTION = { source: "usage_provider" as const, providerId: "ocgo", accountKey: "go" };

// A claude_tty session whose agent switched from the chosen Opus to an older one.
export function switchedSession(patch: Partial<SessionRecord> = {}): SessionRecord {
  return {
    id: "s1",
    backend: "claude_code",
    transport: "claude_tty",
    status: "idle",
    model: "opus",
    fallback_model: "claude-opus-5",
    ...patch,
  } as SessionRecord;
}

// A catalog of the claude_tty pair alone.
export function claudeTtyCatalog(transport: Record<string, boolean>, agent: Record<string, boolean> = {}): BackendCatalog {
  return buildCatalog([
    {
      id: "claude_code",
      transport_id: "claude_tty",
      supported_transports: ["claude_tty"],
      agent_capabilities: {},
      transport_capabilities: transport,
      capabilities: agent,
    } as unknown as BackendDescriptor,
  ]);
}
