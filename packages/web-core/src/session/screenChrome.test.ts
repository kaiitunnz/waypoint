import { describe, expect, it } from "vitest";

import { assistantRedirect, screenChrome } from "./screenChrome";

describe("screenChrome", () => {
  it("leaves a session its title, rail and control commands", () => {
    expect(screenChrome(false)).toEqual({ heading: null, rail: true, controlCommands: true, forks: true, placeholder: null, newSessionFromHere: true, draftName: null });
  });

  it("gives the assistant a fixed heading, its own draft, and none of the others", () => {
    expect(screenChrome(true)).toEqual({ heading: { mark: "⁂", title: "Assistant" }, rail: false, controlCommands: false, forks: false, placeholder: "Ask your assistant", newSessionFromHere: false, draftName: "assistant" });
  });
});

describe("assistantRedirect", () => {
  it("sends the current assistant's own route to its page, keeping the Terminal view", () => {
    expect(assistantRedirect({ source: "assistant" }, "chat", null)).toBe("/assistant");
    expect(assistantRedirect({ source: "assistant" }, "terminal", null)).toBe("/assistant?view=terminal");
    expect(assistantRedirect({ source: "assistant" }, "terminal", "abc")).toBe("/assistant?view=terminal&server=abc");
  });

  it("leaves any other session, a replaced assistant among them, where it is", () => {
    expect(assistantRedirect({ source: "managed" }, "chat", "abc")).toBeNull();
    expect(assistantRedirect(null, "chat", null)).toBeNull();
  });
});
