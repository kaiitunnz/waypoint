import { describe, expect, it } from "vitest";

import { assistantRedirect, screenChrome } from "./screenChrome";

describe("screenChrome", () => {
  it("leaves a session its title, switcher, rail and control commands", () => {
    expect(screenChrome(false)).toEqual({ fixedTitle: null, switcher: true, rail: true, controlCommands: true, placeholder: null, newSessionFromHere: true, draftKey: null });
  });

  it("gives the assistant a fixed title and none of the others", () => {
    expect(screenChrome(true)).toEqual({ fixedTitle: "Assistant", switcher: false, rail: false, controlCommands: false, placeholder: "Ask your assistant", newSessionFromHere: false, draftKey: "assistant" });
  });
});

describe("assistantRedirect", () => {
  it("sends the current assistant's own route to its page, keeping the Terminal view", () => {
    expect(assistantRedirect({ source: "assistant" }, "chat")).toBe("/assistant");
    expect(assistantRedirect({ source: "assistant" }, "terminal")).toBe("/assistant?view=terminal");
  });

  it("leaves any other session, a replaced assistant among them, where it is", () => {
    expect(assistantRedirect({ source: "managed" }, "chat")).toBeNull();
    expect(assistantRedirect(null, "chat")).toBeNull();
  });
});
