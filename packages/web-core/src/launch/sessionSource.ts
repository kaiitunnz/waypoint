import type { Backend, SessionLaunchSettings, SessionPresetSpec, SessionRecord } from "../types";
import type { EnvEntry } from "./env";

// What "Same as this session" reads from an open session.
export type LaunchSession = Pick<
  SessionRecord,
  | "id"
  | "backend"
  | "transport"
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

// How the session's own read failed: a 404, or another failure that the session screen retries.
export type SessionReadFailure = "missing" | "failed" | null;

// Whether a form that holds no record can give up on the session. A 404 is final at once. Any other
// failure may pass, so it is final once the list of live and pinned sessions has answered without the
// session. That list says nothing of an exited session that is not pinned.
export function sessionUnreadable(failure: SessionReadFailure, listed: boolean): boolean {
  return failure === "missing" || (failure === "failed" && listed);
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

// One row per variable the session holds, none showing a value; the form numbers them when it takes
// them. The keys the runtime or the account profile owns are left out: a launch on another account
// must not start on the old one's configuration directory.
export function sourceEnvEntries(settings: Pick<SessionLaunchSettings, "launch_env_keys" | "protected_launch_env_keys">): EnvEntry[] {
  const protectedKeys = new Set(settings.protected_launch_env_keys);
  return settings.launch_env_keys.flatMap((key, index) =>
    protectedKeys.has(key) ? [] : [{ id: index + 1, key, value: "", inherited: true }],
  );
}

// What one read of a session's variables came back with, for the attempt that asked.
export interface LaunchSourceRead {
  attempt: number;
  entries: EnvEntry[] | null;
  error: string | null;
}

export interface LaunchSourceView {
  // `idle` while the source cannot be used; the rows are known only when `ready`.
  status: "idle" | "loading" | "ready" | "error";
  entries: EnvEntry[];
  error: string | null;
}

const NO_ENTRIES: EnvEntry[] = [];

// The attempt a read asks for, and whether it is enabled.
export interface LaunchSourceRun {
  enabled: boolean;
  attempt: number;
}

// A read enabled again asks anew, so the answer to its earlier ask is never taken for its own.
export function followEnabled(run: LaunchSourceRun, enabled: boolean): LaunchSourceRun {
  return run.enabled === enabled ? run : { enabled, attempt: run.attempt + 1 };
}

// A read that answers an earlier attempt is not this attempt's answer: a retry, or a read enabled again,
// shows loading until its own arrives.
export function launchSourceView(read: LaunchSourceRead, attempt: number, enabled: boolean): LaunchSourceView {
  if (!enabled) return { status: "idle", entries: NO_ENTRIES, error: null };
  if (read.attempt !== attempt) return { status: "loading", entries: NO_ENTRIES, error: null };
  if (read.entries) return { status: "ready", entries: read.entries, error: null };
  if (read.error) return { status: "error", entries: NO_ENTRIES, error: read.error };
  return { status: "loading", entries: NO_ENTRIES, error: null };
}
