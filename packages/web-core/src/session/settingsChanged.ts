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
  type UsageLimitSourceValue,
} from "../usageLimitSource";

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
    // A new thread on the same agent account keeps the source; another account, or an adopted
    // thread, starts on its profile's default.
    const keeps = !replacement.threadId && replacement.backend === session.backend && accountProfileId === opened;
    return keeps ? current : (profileUsageDefault(find(accountProfileId), options) ?? PLUGIN_SELECTION);
  }
  if (accountProfileId === opened) return current;
  return usageAfterProfileSwitch(current, find(opened), find(accountProfileId), options);
}

// What a change says about the source. A pick goes with it even where it matches the session's own,
// since the server would otherwise apply a default; without one the server applies the rule the field
// showed.
export function pickedUsageFields(pick: UsageLimitSourceValue | null): UsageSourceFields {
  if (!pick) return {};
  return {
    usage_limit_source: pick.source,
    usage_provider_id: pick.providerId,
    usage_provider_account_key: pick.accountKey,
  };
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
