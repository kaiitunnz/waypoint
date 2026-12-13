import { describe, expect, it } from "vitest";

import {
  shellCommandOf,
  shellDraftOf,
  shellFieldAfterEdit,
  shellFieldAfterKey,
  shellFieldFromDraft,
} from "./shellMode";

const EMPTY_SHELL_FIELD = { shell: false, text: "" };

describe("entering shell mode", () => {
  it("takes a ! typed at the start of the field, where the session offers commands", () => {
    expect(shellFieldAfterEdit(EMPTY_SHELL_FIELD, "!", true)).toEqual({ shell: true, text: "" });
  });

  it("takes a pasted command the same way, and keeps the rest as its text", () => {
    expect(shellFieldAfterEdit(EMPTY_SHELL_FIELD, "!ls -l", true)).toEqual({ shell: true, text: "ls -l" });
  });

  it("leaves a ! elsewhere as text", () => {
    expect(shellFieldAfterEdit(EMPTY_SHELL_FIELD, "!", false)).toEqual({ shell: false, text: "!" });
    expect(shellFieldAfterEdit({ shell: false, text: "hi" }, "hi!", true)).toEqual({ shell: false, text: "hi!" });
    expect(shellFieldAfterEdit({ shell: false, text: "hi" }, "h!i", true)).toEqual({ shell: false, text: "h!i" });
  });

  it("takes a ! typed before text, which then is the command", () => {
    expect(shellFieldAfterEdit({ shell: false, text: "ls" }, "!ls", true)).toEqual({ shell: true, text: "ls" });
  });

  it("keeps a ! typed in shell mode as part of the command", () => {
    expect(shellFieldAfterEdit({ shell: true, text: "" }, "!", true)).toEqual({ shell: true, text: "!" });
  });
});

describe("leaving shell mode", () => {
  it("leaves on Backspace in an empty field, not with text in it", () => {
    expect(shellFieldAfterKey({ shell: true, text: "" }, "Backspace")).toEqual(EMPTY_SHELL_FIELD);
    expect(shellFieldAfterKey({ shell: true, text: "ls" }, "Backspace")).toBeNull();
  });

  it("leaves on Escape and keeps what was typed", () => {
    expect(shellFieldAfterKey({ shell: true, text: "ls" }, "Escape")).toEqual({ shell: false, text: "ls" });
    expect(shellFieldAfterKey({ shell: true, text: "" }, "Escape")).toEqual(EMPTY_SHELL_FIELD);
    // Text that starts with a `!` would read back as the mode, so Escape leaves it.
    expect(shellFieldAfterKey({ shell: true, text: "!x" }, "Escape")).toBeNull();
  });

  it("is not involved for a field in no mode, or another key", () => {
    expect(shellFieldAfterKey({ shell: false, text: "" }, "Backspace")).toBeNull();
    expect(shellFieldAfterKey({ shell: false, text: "x" }, "Escape")).toBeNull();
    expect(shellFieldAfterKey({ shell: true, text: "" }, "a")).toBeNull();
  });
});

describe("the unsent draft", () => {
  it("holds the mode as the ! before the command and restores it", () => {
    const field = { shell: true, text: "ls" };
    expect(shellDraftOf(field)).toBe("!ls");
    expect(shellFieldFromDraft("!ls", true)).toEqual(field);
    expect(shellDraftOf({ shell: false, text: "hi" })).toBe("hi");
  });

  it("restores a draft as text where the session offers no commands", () => {
    expect(shellFieldFromDraft("!ls", false)).toEqual({ shell: false, text: "!ls" });
  });
});

describe("the command to run", () => {
  it("is the field's text in shell mode, unless it is blank", () => {
    expect(shellCommandOf({ shell: true, text: " ls -l " })).toBe("ls -l");
    expect(shellCommandOf({ shell: true, text: "  " })).toBeNull();
    expect(shellCommandOf({ shell: false, text: "ls" })).toBeNull();
  });
});
