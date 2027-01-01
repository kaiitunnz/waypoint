import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, fetchSession, setSessionEffort, setSessionModel } from "../api";
import { ConnectCancelled } from "../errors";
import { claudeTtyCatalog, switchedSession } from "../test-helpers";
import type { SessionRecord } from "../types";
import { assistantSettingsControls, useSessionSettings, type SessionSettingsController } from "./useSessionSettings";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  fetchSession: vi.fn(),
  setSessionEffort: vi.fn(),
  setSessionModel: vi.fn(),
}));
// The form counts a change only once it has loaded, by effects a static render does not run, so the
// model reads as changed, and with it whatever a test stages.
const staged = vi.hoisted(() => ({ transport: false, permission: false, effort: false }));
vi.mock("../session/settingsChanged", async (original) => ({
  ...(await original<typeof import("../session/settingsChanged")>()),
  transportStaged: () => staged.transport,
  settingsChanged: () => ({
    title: false,
    transport: staged.transport,
    profile: false,
    permission: staged.permission,
    model: true,
    effort: staged.effort,
    usage: false,
    args: false,
    config: false,
    env: false,
  }),
}));

const accountProfilesFor = () => [];

const switched = switchedSession();

const interrupting = { supports_set_model_with_restart: true, settings_change_interrupts_turn: true };
const keeping = claudeTtyCatalog({ ...interrupting, supports_switch_back_in_place: true });
const restarting = claudeTtyCatalog(interrupting);

// The form once the chosen model has been picked again.
function pickedBack(session: SessionRecord, catalog = keeping) {
  const confirmRestart = vi.fn(() => false);
  const onApplied = vi.fn();
  let controller: SessionSettingsController | null = null;
  let picked = false;
  function Probe() {
    controller = useSessionSettings({ host: "h", token: "t", open: true, session, catalog, confirmRestart, onApplied });
    if (!picked) {
      picked = true;
      controller.setModel("opus");
    }
    return null;
  }
  renderToStaticMarkup(createElement(Probe));
  return { controller: controller as unknown as SessionSettingsController, confirmRestart, onApplied };
}

beforeEach(() => {
  Object.assign(staged, { transport: false, permission: false, effort: false });
});

describe("a settings form's switch back", () => {
  const during =
    "Restart Claude Code with opus? The current turn is interrupted, its background tasks end, and the session resumes with the new settings.";

  it("shows the restart question in place of the general warnings during a turn", () => {
    const { controller } = pickedBack({ ...switched, status: "running" });
    expect(controller.plan.warnings).toEqual([during]);
  });

  it("shows it between turns too where the transport cannot switch back in place", () => {
    const { controller } = pickedBack(switched, restarting);
    expect(controller.plan.warnings).toEqual([
      "Restart Claude Code with opus? Its background tasks end, and the session resumes with the new settings.",
    ]);
  });

  const keepingWith = (restarts: Record<string, boolean>) =>
    claudeTtyCatalog({ ...interrupting, ...restarts, supports_switch_back_in_place: true });

  it.each([
    ["effort", keepingWith({ supports_set_effort_with_restart: true })],
    ["permission", keepingWith({ supports_set_permission_mode_with_restart: true })],
    ["transport", keepingWith({})],
  ] as const)("leaves the switch back to the restart a staged %s change makes", (field, catalog) => {
    staged[field] = true;
    const { controller } = pickedBack({ ...switched, status: "running" }, catalog);
    expect(controller.plan.restartCount).toBe(1);
    expect(controller.plan.warnings).not.toContain(during);
  });

  it("words no restart question where the apply restarts twice", () => {
    staged.effort = true;
    const { controller } = pickedBack({ ...switched, status: "running" });
    expect(controller.plan.warnings).toEqual([
      "Applying these changes will restart the session 2 times and resume it.",
      "The current turn will be interrupted.",
    ]);
  });

  it("asks about the session as it stands once refused, not as the form opened", async () => {
    vi.mocked(setSessionModel).mockRejectedValueOnce(new ApiError("restart-required", 409));
    vi.mocked(fetchSession).mockResolvedValue({ ...switched, status: "running" });
    const { controller, confirmRestart, onApplied } = pickedBack(switched);
    expect(controller.plan.warnings).toEqual([]);
    await expect(controller.apply()).resolves.toBe(false);
    expect(onApplied.mock.calls).toEqual([[{ ...switched, status: "running" }]]);
    expect(fetchSession).toHaveBeenCalledWith("h", "t", "s1");
    expect(confirmRestart).toHaveBeenCalledWith(expect.objectContaining({ detail: during }));
  });
});

describe("a failed apply handed to its caller", () => {
  it("says an earlier step went through", async () => {
    staged.effort = true;
    vi.mocked(setSessionModel).mockResolvedValueOnce(switched);
    vi.mocked(setSessionEffort).mockRejectedValueOnce(new ApiError("down", 502));
    const onFailure = vi.fn();
    await expect(pickedBack(switched).controller.apply({ onFailure })).resolves.toBe(false);
    expect(onFailure).toHaveBeenCalledWith(expect.any(ApiError), true);
  });

  it("says none did where the first step fails, and nothing where connecting was cancelled", async () => {
    const onFailure = vi.fn();
    vi.mocked(setSessionModel).mockRejectedValueOnce(new ApiError("no", 400));
    await expect(pickedBack(switched).controller.apply({ onFailure })).resolves.toBe(false);
    expect(onFailure.mock.calls).toEqual([[expect.any(ApiError), false]]);
    vi.mocked(setSessionModel).mockRejectedValueOnce(new ConnectCancelled());
    await expect(pickedBack(switched).controller.apply({ onFailure })).resolves.toBe(false);
    expect(onFailure).toHaveBeenCalledTimes(1);
  });
});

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

// The assistant's form after the picks a person makes, in order. Each pick is made in its own render.
function assistantPicks(...picks: ((controller: SessionSettingsController) => void)[]) {
  const session = { ...switched, account_profile_id: "work" };
  const assistantControls = assistantSettingsControls({ accountProfilesFor, onSwitchBackend: vi.fn(), onAttachThread: vi.fn() });
  let controller: SessionSettingsController | null = null;
  let made = 0;
  function Probe() {
    controller = useSessionSettings({ host: "h", token: "t", open: true, session, catalog: keeping, isAssistant: true, assistantControls });
    if (made < picks.length) picks[made++](controller);
    return null;
  }
  renderToStaticMarkup(createElement(Probe));
  return controller as unknown as SessionSettingsController;
}

describe("the assistant's staged picks", () => {
  const account = (id: string) => (form: SessionSettingsController) => form.setAccountProfileId(id);
  const agent = (id: string) => (form: SessionSettingsController) => form.setAssistantBackend(id);
  const thread = (form: SessionSettingsController) => form.setAssistantThreadId("thread-1");

  it("drops the old agent's account with another agent", () => {
    expect(assistantPicks(account("work"), agent("codex")).accountProfileId).toBeNull();
  });

  it("keeps the staged account where the current agent is picked again", () => {
    expect(assistantPicks(account("personal"), agent("claude_code")).accountProfileId).toBe("personal");
  });

  it("drops the staged interface and thread when another agent is picked", () => {
    const picked = assistantPicks(thread, (form) => form.setAssistantTransport("tmux"), agent("codex"));
    expect(picked.assistantThreadId).toBeNull();
    expect(picked.assistantTransport).toBeNull();
  });

  it("drops a staged thread with another account, and keeps it with the same one", () => {
    expect(assistantPicks(account("work"), thread, account("personal")).assistantThreadId).toBeNull();
    expect(assistantPicks(account("work"), thread, account("work")).assistantThreadId).toBe("thread-1");
  });
});
