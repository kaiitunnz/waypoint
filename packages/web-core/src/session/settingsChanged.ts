import { ASSISTANT_KEPT } from "../assistant";
import { defaultTransportFor, type BackendCatalog } from "../backends";
import type {
  AccountProfile,
  Backend,
  SessionLaunchSettings,
  SessionRecord,
  UsageProviderOption,
  UsageSourceFields,
} from "../types";
import {
  PLUGIN_SELECTION,
  profileUsageDefault,
  sameSelection,
  selectionFromRecord,
  usageAfterProfileSwitch,
  usageSourceFields,
  type UsageLimitSourceValue,
} from "../usageLimitSource";

export function replacementWarning(endedWord: "stopped" | "exited"): string {
  return endedWord === "exited"
    ? ASSISTANT_KEPT
    : "The assistant conversation will be replaced and preserved as a stopped session.";
}

// The staged interface, else the session's own for the same agent, else the new agent's default.
export function replacementTransport(
  session: Pick<SessionRecord, "backend" | "transport">,
  backend: Backend,
  staged: string | null,
  catalog: BackendCatalog | undefined,
): string {
  if (staged) return staged;
  return backend === session.backend ? session.transport : (defaultTransportFor(backend, catalog) ?? session.transport);
}

// A staged replacement of the assistant. An adopted thread runs on its own interface, so `transport`
// applies only without `threadId`.
export interface AssistantReplacement {
  backend: Backend;
  transport: string;
  threadId: string | null;
  accountProfileId: string | null;
}

// The calls that replace the assistant's conversation.
export interface ReplacementCalls {
  onSwitchBackend: (backend: Backend, transport: string, accountProfileId: string | null, usage: UsageSourceFields) => Promise<void> | void;
  onAttachThread: (backend: Backend, threadId: string, accountProfileId: string | null, usage: UsageSourceFields) => Promise<void> | void;
}

// Sends a staged replacement: an adopted thread is attached, anything else starts a new conversation.
export async function sendReplacement(
  controls: ReplacementCalls,
  { backend, transport, threadId, accountProfileId }: AssistantReplacement,
  usage: UsageSourceFields,
): Promise<void> {
  if (threadId) await controls.onAttachThread(backend, threadId, accountProfileId, usage);
  else await controls.onSwitchBackend(backend, transport, accountProfileId, usage);
}

export function assistantReplacement(
  session: Pick<SessionRecord, "backend" | "transport">,
  picks: { backend: Backend | null; transport: string | null; threadId: string | null; accountProfileId: string | null },
  catalog: BackendCatalog | undefined,
): AssistantReplacement {
  const backend = picks.backend ?? session.backend;
  return {
    backend,
    transport: replacementTransport(session, backend, picks.transport, catalog),
    threadId: picks.threadId || null,
    accountProfileId: picks.accountProfileId,
  };
}

// Fields whose draft differs from the session's own.
export interface SettingsChanged {
  title: boolean;
  transport: boolean;
  profile: boolean;
  permission: boolean;
  model: boolean;
  effort: boolean;
  usage: boolean;
  args: boolean;
  config: boolean;
  env: boolean;
}

// The Model draft, and whether it was picked while the agent ran another model than the chosen one.
export interface ModelPick {
  model: string | null;
  repicked: boolean;
}

export function pickModel(model: string | null, fallbackModel: string | null): ModelPick {
  return { model, repicked: fallbackModel !== null };
}

// Whether applying the pick switches back, the chosen model's own name included: it was picked while
// the agent ran another model, as it still does.
export function switchesBack(pick: ModelPick, fallbackModel: string | null): boolean {
  return pick.repicked && fallbackModel !== null;
}

export interface SettingsDraft {
  // The latest load succeeded, so the draft holds the session's own values; before that it is blank
  // or stale, and would read as changed in every field.
  loaded: boolean;
  title: string;
  // The interface the draft will use: the session's own until another is picked, null before it loads.
  transport: string | null;
  transportSwitchAvailable: boolean;
  permissionMode: string | null;
  model: string | null;
  // The model was picked while the agent runs another, so applying it switches back.
  switchBack: boolean;
  effort: string | null;
  accountProfileId: string | null;
  usageSelection: UsageLimitSourceValue;
  args: string[];
  config: string[];
  // The environment draft adds, replaces or removes a variable.
  env: boolean;
}

export interface UsageDraft {
  // The account profile the change ends on.
  accountProfileId: string | null;
  // A staged assistant replacement: the agent of the new thread and the thread it adopts, if any.
  replacement: { backend: Backend; threadId: string | null } | null;
}

// The source the "Usage limits from" field shows: the person's pick, else what applying the draft
// gives, else the session's own. `profiles` are those of the agent the draft ends on.
export function stagedUsageSelection(
  session: SessionRecord | null,
  pick: UsageLimitSourceValue | null,
  { accountProfileId, replacement }: UsageDraft,
  profiles: AccountProfile[],
  options: UsageProviderOption[],
): UsageLimitSourceValue {
  if (pick) return pick;
  if (!session) return PLUGIN_SELECTION;
  const current = selectionFromRecord(session);
  const opened = session.account_profile_id ?? null;
  const find = (id: string | null) => profiles.find((profile) => profile.id === id);
  if (replacement) {
    // Mirrors the server's reset and attach rules.
    const keeps = !replacement.threadId && replacement.backend === session.backend && accountProfileId === opened;
    return keeps ? current : (profileUsageDefault(find(accountProfileId), options) ?? PLUGIN_SELECTION);
  }
  if (accountProfileId === opened) return current;
  return usageAfterProfileSwitch(current, find(opened), find(accountProfileId), options);
}

export interface UsageApplyFields {
  // For the request that changes the account profile or replaces the assistant.
  carried: UsageSourceFields;
  // For the source's own request, when no such change is applying.
  separate: Required<UsageSourceFields> | null;
}

export function usageApplyFields(
  pick: UsageLimitSourceValue | null,
  shown: UsageLimitSourceValue,
  draft: { replacement: boolean; profileChanged: boolean; usageChanged: boolean },
): UsageApplyFields {
  if (draft.replacement || draft.profileChanged) {
    // A pick is sent even where it matches the session's own, or the server applies a default over it.
    return { carried: pick ? usageSourceFields(pick) : {}, separate: null };
  }
  return { carried: {}, separate: draft.usageChanged ? usageSourceFields(shown) : null };
}

const sameStringList = (a: readonly string[], b: readonly string[]) => a.length === b.length && a.every((value, index) => value === b[index]);

export function transportStaged(session: SessionRecord | null, draft: Pick<SettingsDraft, "loaded" | "transport" | "transportSwitchAvailable">): boolean {
  return Boolean(draft.loaded && draft.transportSwitchAvailable && draft.transport !== null && session !== null && draft.transport !== session.transport);
}

const NOTHING_CHANGED: SettingsChanged = { title: false, transport: false, profile: false, permission: false, model: false, effort: false, usage: false, args: false, config: false, env: false };

// A staged interface switch suppresses the tuning fields (the target pair may not support
// them, and they cannot apply in the same restart), so they read unchanged meanwhile.
export function settingsChanged(session: SessionRecord | null, launchSettings: SessionLaunchSettings | null, draft: SettingsDraft): SettingsChanged {
  if (!draft.loaded) return NOTHING_CHANGED;
  const transport = transportStaged(session, draft);
  const tuned = (draftValue: string | null, current: string | null | undefined) => Boolean(session && !transport && (draftValue ?? null) !== (current ?? null));
  return {
    title: Boolean(session && draft.title.trim() && draft.title.trim() !== session.title),
    transport,
    profile: Boolean(session && (draft.accountProfileId ?? null) !== (session.account_profile_id ?? null)),
    permission: tuned(draft.permissionMode, session?.permission_mode),
    model: tuned(draft.model, session?.model) || Boolean(session && !transport && draft.switchBack),
    effort: tuned(draft.effort, session?.effort),
    // Applies on its own, so an interface switch leaves it be.
    usage: Boolean(session && !sameSelection(draft.usageSelection, selectionFromRecord(session))),
    args: Boolean(launchSettings && !sameStringList(draft.args, launchSettings.args)),
    config: Boolean(launchSettings && !sameStringList(draft.config, launchSettings.config_overrides)),
    env: draft.env,
  };
}

interface ApplyState {
  loaded: boolean;
  loading: boolean;
  applying: boolean;
  dirty: boolean;
}

// Apply waits for the settings to load, so a draft that failed to load is never written.
export function settingsApplyDisabled({ loaded, loading, applying, dirty }: ApplyState): boolean {
  return !loaded || loading || applying || !dirty;
}
