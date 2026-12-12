import { describe, expect, it } from "vitest";

import {
  canStartFromSession,
  followEnabled,
  launchSourceView,
  sessionBackendUnsupported,
  sessionUnreadable,
  sourceEnvEntries,
  sourceSpec,
  type LaunchSession,
} from "./sessionSource";

const session: LaunchSession = {
  id: "s1",
  backend: "claude_code",
  transport: "claude_tty",
  model: "opus[1m]",
  effort: "high",
  permission_mode: "auto",
  args: ["--verbose"],
  config_overrides: ['a="b"'],
  account_profile_id: "work",
  usage_limit_source: "usage_provider",
  usage_provider_id: "lumid",
  usage_provider_account_key: "me",
};

describe("sourceSpec", () => {
  it("carries every launch field a preset carries, and no variables", () => {
    expect(sourceSpec(session)).toEqual({
      backend: "claude_code",
      transport: "claude_tty",
      model: "opus[1m]",
      effort: "high",
      permission_mode: "auto",
      account_profile_id: "work",
      usage_limit_source: "usage_provider",
      usage_provider_id: "lumid",
      usage_provider_account_key: "me",
      args: ["--verbose"],
      config_overrides: ['a="b"'],
    });
    expect(sourceSpec(session)).not.toHaveProperty("launch_env");
  });

  it("copies the lists, so the form cannot change the session's", () => {
    const spec = sourceSpec(session);
    expect(spec.args).not.toBe(session.args);
    expect(spec.config_overrides).not.toBe(session.config_overrides);
  });

  it("reads a session without a model, account or usage source as the defaults", () => {
    const bare = { ...session, model: null, effort: undefined, permission_mode: undefined, account_profile_id: undefined, usage_limit_source: undefined };
    expect(sourceSpec(bare)).toMatchObject({ model: null, effort: null, permission_mode: null, account_profile_id: null, usage_limit_source: "plugin" });
  });
});

describe("sourceEnvEntries", () => {
  it("lists a row per key with no value, marked as inherited, numbered by position", () => {
    expect(sourceEnvEntries({ launch_env_keys: ["A", "B"], protected_launch_env_keys: ["WAYPOINT_SESSION_ID"] })).toEqual([
      { id: 1, key: "A", value: "", inherited: true },
      { id: 2, key: "B", value: "", inherited: true },
    ]);
  });

  it("leaves out the keys the runtime or the account profile owns", () => {
    const entries = sourceEnvEntries({
      launch_env_keys: ["CLAUDE_CONFIG_DIR", "GH_TOKEN", "WAYPOINT_SESSION_ID"],
      protected_launch_env_keys: ["WAYPOINT_SESSION_ID", "CLAUDE_CONFIG_DIR"],
    });
    expect(entries.map((entry) => entry.key)).toEqual(["GH_TOKEN"]);
    expect(entries[0].id).toBe(2);
  });
});

describe("session checks", () => {
  it("refuses the personal assistant", () => {
    expect(canStartFromSession({ source: "assistant" })).toBe(false);
    expect(canStartFromSession({ source: "managed" })).toBe(true);
    expect(canStartFromSession({ source: "attached_tmux" })).toBe(true);
  });

  it("names the agent a target cannot launch", () => {
    expect(sessionBackendUnsupported(session, ["codex"])).toBe("claude_code");
    expect(sessionBackendUnsupported(session, ["codex", "claude_code"])).toBeNull();
  });
});

describe("launchSourceView", () => {
  const rows = [{ id: 1, key: "A", value: "", inherited: true }];

  it("is idle while the source cannot be used", () => {
    expect(launchSourceView({ attempt: 0, entries: rows, error: null }, 0, false).status).toBe("idle");
  });

  it("is loading until the attempt's own answer arrives, then ready with its rows", () => {
    expect(launchSourceView({ attempt: 0, entries: null, error: null }, 0, true).status).toBe("loading");
    expect(launchSourceView({ attempt: 0, entries: rows, error: null }, 0, true)).toMatchObject({ status: "ready", entries: rows });
  });

  it("shows the error of a failed read, and loading again once a retry starts", () => {
    expect(launchSourceView({ attempt: 0, entries: null, error: "boom" }, 0, true)).toMatchObject({ status: "error", error: "boom" });
    const retrying = launchSourceView({ attempt: 0, entries: null, error: "boom" }, 1, true);
    expect(retrying).toMatchObject({ status: "loading", error: null });
    expect(retrying.entries).toEqual([]);
  });

  it("does not hand the rows of an earlier attempt to a retry", () => {
    expect(launchSourceView({ attempt: 0, entries: rows, error: null }, 1, true).entries).toEqual([]);
  });
});

describe("followEnabled", () => {
  const rows = [{ id: 1, key: "A", value: "", inherited: true }];
  const answered = { attempt: 0, entries: rows, error: null };

  it("keeps the attempt while the read stays as it is", () => {
    const run = { enabled: true, attempt: 0 };
    expect(followEnabled(run, true)).toBe(run);
  });

  it("takes a new attempt when the read is enabled again, so its earlier answer shows as loading", () => {
    let run = { enabled: true, attempt: 0 };
    expect(launchSourceView(answered, run.attempt, run.enabled).status).toBe("ready");
    run = followEnabled(run, false);
    expect(launchSourceView(answered, run.attempt, run.enabled).status).toBe("idle");
    run = followEnabled(run, true);
    expect(run.enabled).toBe(true);
    expect(launchSourceView(answered, run.attempt, run.enabled)).toMatchObject({ status: "loading", entries: [] });
  });
});

describe("sessionUnreadable", () => {
  const read = { known: false, missing: false, failed: false, listed: false };

  it("is never so while a record is held or nothing has failed", () => {
    expect(sessionUnreadable(read)).toBe(false);
    expect(sessionUnreadable({ ...read, listed: true })).toBe(false);
    expect(sessionUnreadable({ ...read, known: true, missing: true, failed: true, listed: true })).toBe(false);
  });

  it("is so at once for a session the backend does not know", () => {
    expect(sessionUnreadable({ ...read, failed: true, missing: true })).toBe(true);
  });

  it("is so for any other failure only once the list has answered without the session", () => {
    expect(sessionUnreadable({ ...read, failed: true })).toBe(false);
    expect(sessionUnreadable({ ...read, failed: true, listed: true })).toBe(true);
  });
});
