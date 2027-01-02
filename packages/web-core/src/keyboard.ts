import { isTextEntry } from "./keyboardInset";

type KeyboardEventLike = Pick<
  globalThis.KeyboardEvent,
  "ctrlKey" | "key" | "metaKey" | "shiftKey"
> & {
  isComposing?: boolean;
  nativeEvent?: {
    isComposing?: boolean;
  };
};

const CONTROL_SELECTORS = [
  "button:not([disabled])",
  "[href]",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
];

const OUT_OF_TAB_ORDER = ':not([tabindex="-1"])';

const FOCUSABLE_SELECTOR = [...CONTROL_SELECTORS, `[tabindex]${OUT_OF_TAB_ORDER}`].join(", ");

// Only what Tab stops on: a roving tab list or a listbox keeps its other items,
// controls included, out of the order with tabindex="-1".
const TAB_STOP_SELECTOR = [...CONTROL_SELECTORS, "[tabindex]"]
  .map((selector) => `${selector}${OUT_OF_TAB_ORDER}`)
  .join(", ");

// A terminal reads Ctrl+K as readline's kill-line and a contenteditable region
// keeps its own editing keys; a page-wide shortcut leaves keys from either alone.
const KEY_OWNER_SELECTOR = '.xterm, [contenteditable]:not([contenteditable="false"])';

export function ownsShortcutKeys(target: EventTarget | null): boolean {
  const element = target as { closest?: (selector: string) => unknown } | null;
  return typeof element?.closest === "function" && element.closest(KEY_OWNER_SELECTOR) !== null;
}

export function isComposingKeyEvent(event: KeyboardEventLike): boolean {
  return event.isComposing === true || event.nativeEvent?.isComposing === true;
}

export function isSwitcherShortcut(
  event: KeyboardEventLike & Pick<globalThis.KeyboardEvent, "altKey">,
): boolean {
  return (
    !isComposingKeyEvent(event) &&
    (event.metaKey || event.ctrlKey) &&
    !event.shiftKey &&
    !event.altKey &&
    event.key.toLowerCase() === "k"
  );
}

// What stands open over the page: a dialog, sheet, drawer, menu or popover. Unlike the switcher's
// shortcut, which still answers over a side drawer, the message box's leaves every one alone.
export const OVERLAY_SELECTOR = '[role="dialog"], [role="menu"]';

type FocusComposerKeyEvent = KeyboardEventLike &
  Pick<globalThis.KeyboardEvent, "altKey" | "repeat" | "defaultPrevented"> & {
    keyCode?: number;
  };

export interface ComposerFocusConditions {
  // A dialog, sheet, drawer, menu or popover is open.
  overlayOpen: boolean;
  // The message box is disabled.
  boxDisabled: boolean;
}

// A field that takes typing, or the terminal, keeps its own keys.
function isTypingTarget(target: EventTarget | null): boolean {
  if (ownsShortcutKeys(target)) return true;
  const element = target as { tagName?: unknown; type?: unknown; isContentEditable?: unknown } | null;
  if (typeof element?.tagName !== "string") return false;
  return isTextEntry({
    tagName: element.tagName,
    type: typeof element.type === "string" ? element.type : undefined,
    isContentEditable: element.isContentEditable === true,
  });
}

// A bare `/` moves the focus to the session's message box. Shift is allowed, since `/` is Shift+7
// on some layouts, so only the key is read and never the code.
export function isFocusComposerShortcut(
  event: FocusComposerKeyEvent,
  target: EventTarget | null,
  { overlayOpen, boxDisabled }: ComposerFocusConditions,
): boolean {
  return (
    !overlayOpen &&
    !boxDisabled &&
    event.key === "/" &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey &&
    !event.repeat &&
    !event.defaultPrevented &&
    !isComposingKeyEvent(event) &&
    event.keyCode !== 229 &&
    !isTypingTarget(target)
  );
}

export function isModifiedEnterShortcut(event: KeyboardEventLike): boolean {
  if (isComposingKeyEvent(event)) {
    return false;
  }
  return event.key === "Enter" && !event.shiftKey && (event.metaKey || event.ctrlKey);
}

export function isUnmodifiedEnterKey(event: KeyboardEventLike): boolean {
  return (
    !isComposingKeyEvent(event) &&
    event.key === "Enter" &&
    !event.metaKey &&
    !event.ctrlKey &&
    !event.shiftKey
  );
}

// Controls that answer Enter themselves.
const ENTER_OWNED_SELECTOR =
  "button, a[href], [role=button], [role=radio], [role=option], [role=checkbox], [role=switch], [role=menuitem]";

// Input types that hold text on one line; every other type answers its own keys.
const TEXT_INPUT_TYPES = new Set([
  "",
  "text",
  "search",
  "email",
  "password",
  "url",
  "tel",
  "number",
  "date",
  "datetime-local",
  "time",
  "month",
  "week",
]);

// Enter submits from a single-line field or with no field focused, and
// Cmd/Ctrl+Enter from a multi-line one, as the composer does.
export function isDialogSubmitKey(event: KeyboardEventLike, target: EventTarget | null): boolean {
  if (isComposingKeyEvent(event)) {
    return false;
  }
  const field = target as { tagName?: string; type?: string; closest?: (selector: string) => unknown } | null;
  if (typeof field?.closest === "function" && field.closest(ENTER_OWNED_SELECTOR) !== null) {
    return false;
  }
  const tag = typeof field?.tagName === "string" ? field.tagName.toLowerCase() : "";
  if (tag === "textarea") {
    return isModifiedEnterShortcut(event);
  }
  if (tag === "select" || tag === "option") {
    return false;
  }
  if (tag === "input") {
    return TEXT_INPUT_TYPES.has(field?.type ?? "") && (isModifiedEnterShortcut(event) || isUnmodifiedEnterKey(event));
  }
  return isUnmodifiedEnterKey(event);
}

export function isInlineMenuAcceptKey(event: KeyboardEventLike): boolean {
  return event.key === "Tab" || isUnmodifiedEnterKey(event);
}

export function trapTabFocus(
  event: globalThis.KeyboardEvent,
  root: HTMLElement | null,
  // `tabStopsOnly` cycles over what Tab stops on, and also wraps from focus on
  // anything else in the root (the root itself, a roving item) with no stop
  // beyond it.
  options: { preventWhenEmpty?: boolean; tabStopsOnly?: boolean } = {},
): boolean {
  if (event.key !== "Tab" || !root) {
    return false;
  }
  const focusable = root.querySelectorAll<HTMLElement>(
    options.tabStopsOnly ? TAB_STOP_SELECTOR : FOCUSABLE_SELECTOR,
  );
  if (focusable.length === 0) {
    if (options.preventWhenEmpty) {
      event.preventDefault();
      return true;
    }
    return false;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  const active = document.activeElement;
  const ahead = event.shiftKey ? Node.DOCUMENT_POSITION_PRECEDING : Node.DOCUMENT_POSITION_FOLLOWING;
  const escaping =
    !root.contains(active) ||
    (options.tabStopsOnly === true &&
      active !== null &&
      !Array.from(focusable).some((node) => node === active || active.compareDocumentPosition(node) & ahead));
  if (event.shiftKey && (active === first || escaping)) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && (active === last || escaping)) {
    event.preventDefault();
    first.focus();
  }
  return true;
}

// A click with the primary button and no modifier, which a link may handle itself; any other leaves
// the browser to open it in a new tab or window.
export function isPlainPrimaryClick(event: { button: number; metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean }): boolean {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
}
