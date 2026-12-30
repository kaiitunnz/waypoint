import { describe, expect, it } from "vitest";

import { MemoryStorage } from "../test-helpers";
import { createDraftStore, draftKey } from "./draftStore";
import { watchDraft } from "./liveDrafts";
import { draftNameFor, openingDraft } from "./openingDraft";

const HOST = "http://127.0.0.1:8797";
const store = () => createDraftStore({ storage: ((memory) => () => memory)(new MemoryStorage()), idle: () => undefined });

describe("draftNameFor", () => {
  it("is the session's unless the field was given one", () => {
    expect(draftNameFor(null, "claude_code-1")).toBe("claude_code-1");
    expect(draftNameFor("assistant", "claude_code-1")).toBe("assistant");
  });
});

describe("openingDraft", () => {
  it("reads the session's own text", () => {
    const drafts = store();
    drafts.write(HOST, "s1", "typed");
    expect(openingDraft(drafts, HOST, "s1", "s1")).toBe("typed");
  });

  it("reads another key, so the text stays when the session behind it is replaced", () => {
    const drafts = store();
    drafts.write(HOST, "assistant", "typed");
    expect(openingDraft(drafts, HOST, "claude_code-new", "assistant")).toBe("typed");
  });

  it("takes text a mounted field has not written yet", () => {
    const drafts = store();
    drafts.write(HOST, "assistant", "half");
    const stop = watchDraft(draftKey(HOST, "assistant"), () => "half a sentence");
    expect(openingDraft(drafts, HOST, "claude_code-new", "assistant")).toBe("half a sentence");
    stop();
    expect(openingDraft(drafts, HOST, "claude_code-new", "assistant")).toBe("half");
  });

  it("takes over text handed back for the session while no field was open", () => {
    const drafts = store();
    drafts.write(HOST, "claude_code-1", "handed back", true);
    expect(openingDraft(drafts, HOST, "claude_code-1", "assistant")).toBe("handed back");
    expect(drafts.read(HOST, "claude_code-1")).toBe("");
    expect(drafts.read(HOST, "assistant")).toBe("handed back");
  });

  it("keeps newer typed text over handed back text", () => {
    const drafts = store();
    drafts.write(HOST, "assistant", "typed");
    drafts.write(HOST, "claude_code-1", "handed back", true);
    expect(openingDraft(drafts, HOST, "claude_code-1", "assistant")).toBe("typed");
  });

  it("leaves a session's own typed draft where it is", () => {
    const drafts = store();
    drafts.write(HOST, "claude_code-1", "typed on the session screen");
    expect(openingDraft(drafts, HOST, "claude_code-1", "assistant")).toBe("");
    expect(drafts.read(HOST, "claude_code-1")).toBe("typed on the session screen");
  });
});

describe("watchDraft", () => {
  it("keeps the newer field when the older one stops watching", () => {
    const key = draftKey(HOST, "k");
    const older = watchDraft(key, () => "old");
    const newer = watchDraft(key, () => "new");
    older();
    expect(openingDraft(store(), HOST, "k", "k")).toBe("new");
    newer();
  });
});
