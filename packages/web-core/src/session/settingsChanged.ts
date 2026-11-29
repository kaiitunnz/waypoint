import type { SessionLaunchSettings, SessionRecord } from "../types";
import { sameSelection, selectionFromRecord, type UsageLimitSourceValue } from "../usageLimitSource";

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

export interface SettingsDraft {
  // The draft holds the session's own values, which only a successful load puts there.
  loaded: boolean;
  title: string;
  // The interface the draft will use: the session's own until another is picked, null before it loads.
  transport: string | null;
  // Whether this session may switch interface at all.
  transportSwitchAvailable: boolean;
  permissionMode: string | null;
  model: string | null;
  effort: string | null;
  accountProfileId: string | null;
  usageSelection: UsageLimitSourceValue;
  args: string[];
  config: string[];
  // The environment draft adds, replaces or removes a variable.
  env: boolean;
}

const sameStringList = (a: readonly string[], b: readonly string[]) => a.length === b.length && a.every((value, index) => value === b[index]);

export function transportStaged(session: SessionRecord | null, draft: Pick<SettingsDraft, "transport" | "transportSwitchAvailable">): boolean {
  return Boolean(draft.transportSwitchAvailable && draft.transport !== null && session !== null && draft.transport !== session.transport);
}

const NOTHING_CHANGED: SettingsChanged = { title: false, transport: false, profile: false, permission: false, model: false, effort: false, usage: false, args: false, config: false, env: false };

// A staged interface switch suppresses the tuning fields (the target pair may not support
// them, and they cannot apply in the same restart), so they read unchanged meanwhile. A draft
// that never loaded is blank, so it differs from everything and stands for no change.
export function settingsChanged(session: SessionRecord | null, launchSettings: SessionLaunchSettings | null, draft: SettingsDraft): SettingsChanged {
  if (!draft.loaded) return NOTHING_CHANGED;
  const transport = transportStaged(session, draft);
  const tuned = (draftValue: string | null, current: string | null | undefined) => Boolean(session && !transport && (draftValue ?? null) !== (current ?? null));
  return {
    title: Boolean(session && draft.title.trim() && draft.title.trim() !== session.title),
    transport,
    profile: Boolean(session && (draft.accountProfileId ?? null) !== (session.account_profile_id ?? null)),
    permission: tuned(draft.permissionMode, session?.permission_mode),
    model: tuned(draft.model, session?.model),
    effort: tuned(draft.effort, session?.effort),
    // Applies on its own, so an interface switch leaves it be.
    usage: Boolean(session && !sameSelection(draft.usageSelection, selectionFromRecord(session))),
    args: Boolean(launchSettings && !sameStringList(draft.args, launchSettings.args)),
    config: Boolean(launchSettings && !sameStringList(draft.config, launchSettings.config_overrides)),
    env: draft.env,
  };
}

export interface ApplyState {
  loaded: boolean;
  // A load is going, or a quiet one after an apply.
  loading: boolean;
  applying: boolean;
  dirty: boolean;
}

// Apply waits for the settings to load, so a draft that failed to load is never written.
export function settingsApplyDisabled({ loaded, loading, applying, dirty }: ApplyState): boolean {
  return !loaded || loading || applying || !dirty;
}
