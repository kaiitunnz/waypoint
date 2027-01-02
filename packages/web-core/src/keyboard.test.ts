import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  isComposingKeyEvent,
  isDialogSubmitKey,
  isFocusComposerShortcut,
  isInlineMenuAcceptKey,
  isModifiedEnterShortcut,
  isPlainPrimaryClick,
  isSwitcherShortcut,
  ownsShortcutKeys,
  isUnmodifiedEnterKey,
  OVERLAY_SELECTOR,
  trapTabFocus,
} from "./keyboard";

type Keys = {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  shiftKey?: boolean;
  isComposing?: boolean;
  nativeEvent?: { isComposing?: boolean };
};
const key = (init: Keys) => ({ ctrlKey: false, metaKey: false, shiftKey: false, ...init });
const react = (init: Keys) => key(init) as unknown as ReactKeyboardEvent<HTMLTextAreaElement>;

describe("isComposingKeyEvent", () => {
  it("detects composition on the event or its native event", () => {
    expect(isComposingKeyEvent(key({ key: "a", isComposing: true }))).toBe(true);
    expect(isComposingKeyEvent(key({ key: "a", nativeEvent: { isComposing: true } }))).toBe(true);
    expect(isComposingKeyEvent(key({ key: "a" }))).toBe(false);
    expect(isComposingKeyEvent(key({ key: "a", isComposing: false, nativeEvent: {} }))).toBe(false);
  });
});

describe("isModifiedEnterShortcut", () => {
  it("accepts Cmd/Ctrl+Enter without Shift", () => {
    expect(isModifiedEnterShortcut(react({ key: "Enter", metaKey: true }))).toBe(true);
    expect(isModifiedEnterShortcut(react({ key: "Enter", ctrlKey: true }))).toBe(true);
  });

  it("rejects plain Enter, Shift+Enter, other keys and composition", () => {
    expect(isModifiedEnterShortcut(react({ key: "Enter" }))).toBe(false);
    expect(isModifiedEnterShortcut(react({ key: "Enter", metaKey: true, shiftKey: true }))).toBe(false);
    expect(isModifiedEnterShortcut(react({ key: "a", metaKey: true }))).toBe(false);
    expect(isModifiedEnterShortcut(react({ key: "Enter", metaKey: true, isComposing: true }))).toBe(false);
  });
});

describe("isUnmodifiedEnterKey", () => {
  it("accepts a bare Enter only", () => {
    expect(isUnmodifiedEnterKey(key({ key: "Enter" }))).toBe(true);
    for (const modifier of ["ctrlKey", "metaKey", "shiftKey"] as const) {
      expect(isUnmodifiedEnterKey(key({ key: "Enter", [modifier]: true }))).toBe(false);
    }
    expect(isUnmodifiedEnterKey(key({ key: "Enter", isComposing: true }))).toBe(false);
    expect(isUnmodifiedEnterKey(key({ key: "Tab" }))).toBe(false);
  });
});

describe("isDialogSubmitKey", () => {
  const field = (tagName: string, type?: string) => ({ tagName, type, closest: () => null }) as unknown as EventTarget;
  const button = (tagName = "BUTTON") => ({ tagName, closest: () => ({}) }) as unknown as EventTarget;

  it("submits on Enter in a single-line field, and on Cmd/Ctrl+Enter too", () => {
    expect(isDialogSubmitKey(key({ key: "Enter" }), field("INPUT", "text"))).toBe(true);
    expect(isDialogSubmitKey(key({ key: "Enter", metaKey: true }), field("INPUT"))).toBe(true);
    expect(isDialogSubmitKey(key({ key: "Enter", ctrlKey: true }), field("INPUT", "datetime-local"))).toBe(true);
  });

  it("keeps Enter as a newline in a multi-line field and submits on Cmd/Ctrl+Enter", () => {
    expect(isDialogSubmitKey(key({ key: "Enter" }), field("TEXTAREA"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter", shiftKey: true }), field("TEXTAREA"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter", metaKey: true }), field("TEXTAREA"))).toBe(true);
    expect(isDialogSubmitKey(key({ key: "Enter", ctrlKey: true }), field("TEXTAREA"))).toBe(true);
  });

  it("submits on a bare Enter when no field or control has focus", () => {
    expect(isDialogSubmitKey(key({ key: "Enter" }), null)).toBe(true);
    expect(isDialogSubmitKey(key({ key: "Enter" }), { tagName: "DIV" } as unknown as EventTarget)).toBe(true);
  });

  it("leaves Enter to a focused control and never submits on a changed key", () => {
    expect(isDialogSubmitKey(key({ key: "Enter" }), button())).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter" }), button("A"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter" }), field("SELECT"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter" }), field("INPUT", "checkbox"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter" }), field("INPUT", "file"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter" }), button("A"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "a" }), field("INPUT"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Escape" }), field("INPUT"))).toBe(false);
  });

  it("ignores a key pressed during IME composition", () => {
    expect(isDialogSubmitKey(key({ key: "Enter", isComposing: true }), field("INPUT"))).toBe(false);
    expect(isDialogSubmitKey(key({ key: "Enter", nativeEvent: { isComposing: true } }), field("INPUT"))).toBe(false);
  });
});

describe("isInlineMenuAcceptKey", () => {
  it("accepts Tab and a bare Enter", () => {
    expect(isInlineMenuAcceptKey(key({ key: "Tab" }))).toBe(true);
    expect(isInlineMenuAcceptKey(key({ key: "Enter" }))).toBe(true);
  });

  it("accepts Tab even with modifiers or during composition, but not a modified Enter", () => {
    expect(isInlineMenuAcceptKey(key({ key: "Tab", shiftKey: true }))).toBe(true);
    expect(isInlineMenuAcceptKey(key({ key: "Tab", isComposing: true }))).toBe(true);
    expect(isInlineMenuAcceptKey(key({ key: "Enter", shiftKey: true }))).toBe(false);
    expect(isInlineMenuAcceptKey(key({ key: "ArrowDown" }))).toBe(false);
  });
});

describe("trapTabFocus", () => {
  afterEach(() => vi.unstubAllGlobals());

  // A root holding, in document order, a tab stop, a non-stop, the other tab stop
  // and a trailing non-stop; `focused` picks what holds focus.
  type Spot = "root" | "first" | "middle" | "last" | "trailing" | "outside";
  let selector = "";
  function press(focused: Spot, shiftKey: boolean, tabStopsOnly?: boolean) {
    const order: Spot[] = ["root", "first", "middle", "last", "trailing"];
    const moved: string[] = [];
    const nodes = new Map(
      order.map((spot) => [
        spot,
        {
          spot,
          focus: () => moved.push(spot),
          compareDocumentPosition: (other: { spot: Spot }) =>
            order.indexOf(other.spot) < order.indexOf(spot) ? 2 : 4,
        },
      ]),
    );
    const root = {
      ...nodes.get("root")!,
      querySelectorAll: (query: string) => {
        selector = query;
        return [nodes.get("first")!, nodes.get("last")!];
      },
      contains: (node: { spot: Spot }) => node.spot !== "outside",
    };
    const active = focused === "root" ? root : (nodes.get(focused) ?? { spot: "outside" });
    vi.stubGlobal("document", { activeElement: active });
    vi.stubGlobal("Node", { DOCUMENT_POSITION_PRECEDING: 2, DOCUMENT_POSITION_FOLLOWING: 4 });
    const event = { ...key({ key: "Tab", shiftKey }), preventDefault: vi.fn() };
    trapTabFocus(event as unknown as KeyboardEvent, root as unknown as HTMLElement, { tabStopsOnly });
    return moved;
  }

  it("does nothing for non-Tab keys or a missing root", () => {
    expect(trapTabFocus(key({ key: "a" }) as unknown as KeyboardEvent, {} as HTMLElement)).toBe(false);
    expect(trapTabFocus(key({ key: "Tab" }) as unknown as KeyboardEvent, null)).toBe(false);
  });

  it("wraps at either end and pulls focus back from outside", () => {
    expect(press("last", false)).toEqual(["first"]);
    expect(press("first", true)).toEqual(["last"]);
    expect(press("outside", false)).toEqual(["first"]);
    expect(press("first", false)).toEqual([]);
  });

  it("leaves a control out of the tab order out of the cycle, only when asked to", () => {
    press("first", false);
    expect(selector).toBe(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    );
    press("first", false, true);
    const parts = selector.split(", ");
    expect(parts).toHaveLength(6);
    expect(parts.every((part) => part.endsWith(':not([tabindex="-1"])'))).toBe(true);
  });

  it("wraps from a non-stop with nothing beyond it, only when asked to", () => {
    expect(press("root", true, true)).toEqual(["last"]);
    expect(press("trailing", false, true)).toEqual(["first"]);
    expect(press("root", true)).toEqual([]);
    expect(press("trailing", false)).toEqual([]);
  });

  it("leaves Tab to the browser from a non-stop with a stop beyond it", () => {
    expect(press("root", false, true)).toEqual([]);
    expect(press("middle", false, true)).toEqual([]);
    expect(press("middle", true, true)).toEqual([]);
    expect(press("trailing", true, true)).toEqual([]);
  });
});

describe("ownsShortcutKeys", () => {
  const target = (matches: boolean) => ({ closest: vi.fn(() => (matches ? {} : null)) }) as unknown as EventTarget;

  it("is true inside a terminal or an editable region", () => {
    expect(ownsShortcutKeys(target(true))).toBe(true);
    expect(ownsShortcutKeys(target(false))).toBe(false);
  });

  it("asks for a terminal and for editable text that is not turned off", () => {
    const closest = vi.fn(() => null);
    ownsShortcutKeys({ closest } as unknown as EventTarget);
    expect(closest).toHaveBeenCalledWith('.xterm, [contenteditable]:not([contenteditable="false"])');
  });

  it("is false for no target or a target that is not an element", () => {
    expect(ownsShortcutKeys(null)).toBe(false);
    expect(ownsShortcutKeys({} as EventTarget)).toBe(false);
  });
});

describe("isSwitcherShortcut", () => {
  const key = (overrides: Record<string, unknown> = {}) =>
    ({ key: "k", metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, ...overrides }) as Parameters<
      typeof isSwitcherShortcut
    >[0];

  it("is Cmd or Ctrl plus K, and nothing else", () => {
    expect(isSwitcherShortcut(key({ metaKey: true }))).toBe(true);
    expect(isSwitcherShortcut(key({ ctrlKey: true, key: "K" }))).toBe(true);
    expect(isSwitcherShortcut(key())).toBe(false);
    expect(isSwitcherShortcut(key({ ctrlKey: true, shiftKey: true }))).toBe(false);
    expect(isSwitcherShortcut(key({ ctrlKey: true, altKey: true }))).toBe(false);
    expect(isSwitcherShortcut(key({ ctrlKey: true, key: "j" }))).toBe(false);
    expect(isSwitcherShortcut(key({ ctrlKey: true, isComposing: true }))).toBe(false);
  });
});

describe("isFocusComposerShortcut", () => {
  const slash = (overrides: Record<string, unknown> = {}) =>
    ({
      key: "/",
      ctrlKey: false,
      metaKey: false,
      shiftKey: false,
      altKey: false,
      repeat: false,
      defaultPrevented: false,
      ...overrides,
    }) as unknown as Parameters<typeof isFocusComposerShortcut>[0];
  // `owned` is true inside a `.xterm` or an editable region, which owns its keys.
  const target = (tagName: string, extra: Record<string, unknown> = {}, owned = false) =>
    ({ tagName, closest: () => (owned ? {} : null), ...extra }) as unknown as EventTarget;
  const clear = { overlayOpen: false, boxDisabled: false };

  it("is a bare slash with the focus anywhere that does not take typing", () => {
    expect(isFocusComposerShortcut(slash(), target("BODY"), clear)).toBe(true);
    expect(isFocusComposerShortcut(slash(), null, clear)).toBe(true);
    expect(isFocusComposerShortcut(slash(), target("BUTTON"), clear)).toBe(true);
    expect(isFocusComposerShortcut(slash(), target("A"), clear)).toBe(true);
    expect(isFocusComposerShortcut(slash(), target("DIV", { role: "tab" }), clear)).toBe(true);
    expect(isFocusComposerShortcut(slash(), target("INPUT", { type: "checkbox" }), clear)).toBe(true);
  });

  it("allows Shift, for layouts where the slash is Shift+7", () => {
    expect(isFocusComposerShortcut(slash({ shiftKey: true }), target("BODY"), clear)).toBe(true);
  });

  it("reads the key, never the code", () => {
    expect(isFocusComposerShortcut(slash({ key: "k", code: "Slash" }), target("BODY"), clear)).toBe(false);
    expect(isFocusComposerShortcut(slash({ code: "KeyX" }), target("BODY"), clear)).toBe(true);
  });

  it("leaves the key alone with Ctrl, Cmd or Alt held", () => {
    for (const modifier of ["ctrlKey", "metaKey", "altKey"] as const) {
      expect(isFocusComposerShortcut(slash({ [modifier]: true }), target("BODY"), clear)).toBe(false);
    }
  });

  it("leaves a repeated, default-prevented or composing key alone", () => {
    expect(isFocusComposerShortcut(slash({ repeat: true }), target("BODY"), clear)).toBe(false);
    expect(isFocusComposerShortcut(slash({ defaultPrevented: true }), target("BODY"), clear)).toBe(false);
    expect(isFocusComposerShortcut(slash({ isComposing: true }), target("BODY"), clear)).toBe(false);
    expect(isFocusComposerShortcut(slash({ nativeEvent: { isComposing: true } }), target("BODY"), clear)).toBe(false);
    expect(isFocusComposerShortcut(slash({ keyCode: 229 }), target("BODY"), clear)).toBe(false);
  });

  it("leaves the key alone while an overlay is open or the message box is disabled", () => {
    expect(isFocusComposerShortcut(slash(), target("BODY"), { ...clear, overlayOpen: true })).toBe(false);
    expect(isFocusComposerShortcut(slash(), target("BODY"), { ...clear, boxDisabled: true })).toBe(false);
  });

  it("treats dialogs (sheets, drawers, popovers) and menus as open over the page", () => {
    expect(OVERLAY_SELECTOR).toBe('[role="dialog"], [role="menu"]');
  });

  it("leaves the key to anything that takes typing or the terminal", () => {
    for (const field of [
      target("TEXTAREA"),
      target("SELECT"),
      target("INPUT", { type: "text" }),
      target("INPUT", { type: "search" }),
      target("INPUT", { type: "number" }),
      target("INPUT"),
      target("DIV", { isContentEditable: true }),
      target("SPAN", {}, true),
      target("TEXTAREA", {}, true),
    ]) {
      expect(isFocusComposerShortcut(slash(), field, clear)).toBe(false);
    }
  });

  it("ignores a target that is not an element", () => {
    expect(isFocusComposerShortcut(slash(), {} as EventTarget, clear)).toBe(true);
  });
});

describe("isPlainPrimaryClick", () => {
  const click = { button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false };

  it("accepts the primary button alone", () => {
    expect(isPlainPrimaryClick(click)).toBe(true);
  });

  it("leaves another button or any modifier to the browser", () => {
    expect(isPlainPrimaryClick({ ...click, button: 1 })).toBe(false);
    for (const modifier of ["metaKey", "ctrlKey", "shiftKey", "altKey"] as const) {
      expect(isPlainPrimaryClick({ ...click, [modifier]: true })).toBe(false);
    }
  });
});
