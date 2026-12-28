import { describe, expect, it, vi } from "vitest";

import { assistantSettingsControls } from "./useSessionSettings";

const accountProfilesFor = () => [];

describe("assistantSettingsControls", () => {
  it("passes a switch and an attach through to the assistant's lifecycle", async () => {
    const onSwitchBackend = vi.fn().mockResolvedValue(undefined);
    const onAttachThread = vi.fn();
    const controls = assistantSettingsControls({ accountProfilesFor, onSwitchBackend, onAttachThread });
    const picked = { usage_limit_source: "plugin" as const };
    await controls.onSwitchBackend("codex", "codex_app_server", "profile-1", picked);
    await controls.onAttachThread("claude_code", "thread-1", null, {});
    expect(onSwitchBackend).toHaveBeenCalledWith("codex", "codex_app_server", "profile-1", picked);
    expect(onAttachThread).toHaveBeenCalledWith("claude_code", "thread-1", null, {});
  });

  it("waits for a lifecycle step that is still going, and shows its failure", async () => {
    let finish: () => void = () => undefined;
    const pending = new Promise<void>((resolve) => {
      finish = resolve;
    });
    const controls = assistantSettingsControls({
      accountProfilesFor,
      onSwitchBackend: () => pending,
      onAttachThread: () => Promise.reject(new Error("no thread")),
    });
    let done = false;
    const step = controls.onSwitchBackend("codex", "codex_app_server", null, {}).then(() => {
      done = true;
    });
    await Promise.resolve();
    expect(done).toBe(false);
    finish();
    await step;
    expect(done).toBe(true);
    await expect(controls.onAttachThread("claude_code", "t", null, {})).rejects.toThrow("no thread");
  });
});
