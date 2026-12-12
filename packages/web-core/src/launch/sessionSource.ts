import type { BackendCatalog } from "../backends";
import { agentModelLabel } from "../sessionPresentation";
import type { Backend, SessionLaunchSettings, SessionPresetSpec, SessionRecord } from "../types";
import type { EnvEntry } from "./env";

// What "Same as this session" reads from an open session.
export type LaunchSession = Pick<
  SessionRecord,
  | "id"
  | "backend"
  | "source"
  | "transport"
  | "title"
  | "cwd"
  | "launch_target_id"
  | "model"
  | "effort"
  | "permission_mode"
  | "args"
  | "config_overrides"
  | "account_profile_id"
  | "usage_limit_source"
  | "usage_provider_id"
  | "usage_provider_account_key"
>;

// The personal assistant's environment is never inherited, and the API refuses it.
export function canStartFromSession(session: Pick<SessionRecord, "source">): boolean {
  return session.source !== "assistant";
}

// The session's agent when the host or target cannot launch it, as for a preset.
export function sessionBackendUnsupported(session: Pick<SessionRecord, "backend">, launchable: Backend[]): Backend | null {
  return launchable.includes(session.backend) ? null : session.backend;
}

// Everything a preset fills except the variables, whose values stay on the server.
export function sourceSpec(session: LaunchSession): SessionPresetSpec {
  return {
    backend: session.backend,
    transport: session.transport,
    model: session.model ?? null,
    effort: session.effort ?? null,
    permission_mode: session.permission_mode ?? null,
    account_profile_id: session.account_profile_id ?? null,
    usage_limit_source: session.usage_limit_source ?? "plugin",
    usage_provider_id: session.usage_provider_id ?? null,
    usage_provider_account_key: session.usage_provider_account_key ?? null,
    args: [...session.args],
    config_overrides: [...session.config_overrides],
  };
}

// One row per variable the session holds, none showing a value. The keys the
// runtime or the account profile owns are left out: a launch on another account
// must not start on the old one's configuration directory.
export function sourceEnvEntries(settings: Pick<SessionLaunchSettings, "launch_env_keys" | "protected_launch_env_keys">): EnvEntry[] {
  const protectedKeys = new Set(settings.protected_launch_env_keys);
  return settings.launch_env_keys.flatMap((key, index) =>
    protectedKeys.has(key) ? [] : [{ id: index + 1, key, value: "", inherited: true }],
  );
}

// "Claude Code, Opus 5.5".
export function sourceSubLabel(session: SessionRecord, catalog: BackendCatalog): string {
  return agentModelLabel(session, catalog);
}
