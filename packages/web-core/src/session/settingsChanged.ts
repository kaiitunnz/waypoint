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

// A staged interface switch suppresses the tuning fields (the target pair may not support
// them, and they cannot apply in the same restart), so they read unchanged meanwhile.
export function settingsChanged(session: SessionRecord | null, launchSettings: SessionLaunchSettings | null, draft: SettingsDraft): SettingsChanged {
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
