import { describe, expect, it } from "vitest";

import { readSettled } from "./useWorkspaceGit";

describe("readSettled", () => {
  it("is settled by an answer to the read made for the current key", () => {
    expect(readSettled({ sessionId: "s", key: "1:idle" }, "s", "1:idle")).toBe(true);
  });

  it("is not settled while a read for a newer key is out, or before any answer", () => {
    expect(readSettled({ sessionId: "s", key: "1:idle" }, "s", "2:idle")).toBe(false);
    expect(readSettled(null, "s", "1:idle")).toBe(false);
  });

  it("is not settled by another session's answer", () => {
    expect(readSettled({ sessionId: "other", key: "1:idle" }, "s", "1:idle")).toBe(false);
  });
});
