import { createElement, useState, type ChangeEvent, type FocusEvent, type KeyboardEvent } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import type { SessionRecord } from "../types";
import { useTitleEdit, type TitleEditControls } from "./useTitleEdit";

// A server render runs no effects; the hook's are captured to run by hand.
const captured = vi.hoisted(() => ({ layout: [] as { effect: () => void; deps?: unknown[] }[], effect: [] as (() => void | (() => void))[] }));
vi.mock("react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react")>()),
  useLayoutEffect: (effect: () => void, deps?: unknown[]) => void captured.layout.push({ effect, deps }),
  useEffect: (effect: () => void | (() => void)) => void captured.effect.push(effect),
}));

const session = { id: "s1", title: "Old" } as SessionRecord;

// The record arrives after the first render, as a session's does. The handlers read a ref, so those
// of the last render follow the edit.
function mount(rename: (record: SessionRecord, title: string) => Promise<void>) {
  captured.layout.length = 0;
  captured.effect.length = 0;
  let controls: TitleEditControls | null = null;
  function Probe() {
    const [record, setRecord] = useState<SessionRecord | null>(null);
    controls = useTitleEdit(record, rename);
    if (!record) setRecord(session);
    return null;
  }
  renderToStaticMarkup(createElement(Probe));
  const edit = controls as unknown as TitleEditControls;
  const focus = vi.fn();
  edit.triggerRef.current = { focus } as unknown as HTMLButtonElement;
  // The last render's two layout effects: the refocus has dependencies, the other has none.
  const last = captured.layout.slice(-2);
  const refocus = last.find((layout) => layout.deps)!.effect;
  const unmount = captured.effect[0]() as () => void;
  // Keeps the unmount save current.
  last.find((layout) => !layout.deps)!.effect();
  return {
    edit,
    focus,
    unmount,
    // The refocus effect, as the next render runs it.
    rendered: () => refocus(),
    type: (value: string) => edit.inputProps.onChange({ target: { value } } as ChangeEvent<HTMLInputElement>),
    key: (name: string, extra: { ctrlKey?: boolean } = {}) => {
      const event = { key: name, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, preventDefault: vi.fn(), ...extra };
      edit.inputProps.onKeyDown(event as unknown as KeyboardEvent<HTMLInputElement>);
      return event;
    },
    // `stillFocused` is the blur a window losing the focus makes.
    blur: (stillFocused = false) => {
      const field = { ownerDocument: { activeElement: null as unknown } };
      if (stillFocused) field.ownerDocument.activeElement = field;
      edit.inputProps.onBlur({ currentTarget: field } as unknown as FocusEvent<HTMLInputElement>);
    },
  };
}

const pending = () => new Promise<void>(() => undefined);

describe("useTitleEdit", () => {
  it("gives nothing until there is a session, then the field, its draft and the title being saved", () => {
    const rename = vi.fn(pending);
    const seen: ([boolean, string, string] | null)[] = [];
    const steps: ((edit: TitleEditControls) => void)[] = [
      (edit) => edit.start(),
      (edit) => edit.inputProps.onChange({ target: { value: "One" } } as ChangeEvent<HTMLInputElement>),
      (edit) => edit.inputProps.onBlur({ currentTarget: { ownerDocument: { activeElement: null } } } as unknown as FocusEvent<HTMLInputElement>),
    ];
    // One step a render: a server render takes the state it sets and renders again.
    function Probe() {
      const [record, setRecord] = useState<SessionRecord | null>(null);
      const [step, setStep] = useState(0);
      const edit = useTitleEdit(record, rename);
      seen.push(edit && [edit.editing, edit.inputProps.value, edit.title]);
      if (!record) setRecord(session);
      else if (edit && step < steps.length) {
        steps[step](edit);
        setStep(step + 1);
      }
      return null;
    }
    renderToStaticMarkup(createElement(Probe));
    expect(seen).toEqual([null, [false, "", "Old"], [true, "Old", "Old"], [true, "One", "Old"], [false, "", "One"]]);
  });

  it("saves once when a blur follows Enter, and returns the focus to the title", () => {
    const rename = vi.fn(pending);
    const field = mount(rename);
    field.edit.start();
    field.type("One");
    expect(field.key("Enter").preventDefault).toHaveBeenCalledOnce();
    field.blur();
    field.rendered();
    expect(rename.mock.calls).toEqual([[session, "One"]]);
    expect(field.focus).toHaveBeenCalledOnce();
  });

  it("saves on leaving the field and leaves the focus where it went", () => {
    const rename = vi.fn(pending);
    const field = mount(rename);
    field.edit.start();
    field.type("One");
    field.blur();
    field.rendered();
    expect(rename).toHaveBeenCalledOnce();
    expect(field.focus).not.toHaveBeenCalled();
  });

  it("keeps editing when the window loses the focus", () => {
    const rename = vi.fn(pending);
    const field = mount(rename);
    field.edit.start();
    field.type("One");
    field.blur(true);
    expect(rename).not.toHaveBeenCalled();
    field.blur();
    expect(rename).toHaveBeenCalledOnce();
  });

  it("saves nothing on Escape", () => {
    const rename = vi.fn(pending);
    const field = mount(rename);
    field.edit.start();
    field.type("One");
    expect(field.key("Escape").preventDefault).toHaveBeenCalledOnce();
    field.blur();
    field.rendered();
    expect(rename).not.toHaveBeenCalled();
    expect(field.focus).toHaveBeenCalledOnce();
  });

  it("saves on the switcher's shortcut and lets the key go on", () => {
    const rename = vi.fn(pending);
    const field = mount(rename);
    field.edit.start();
    field.type("One");
    expect(field.key("k", { ctrlKey: true }).preventDefault).not.toHaveBeenCalled();
    field.rendered();
    expect(rename).toHaveBeenCalledOnce();
    expect(field.focus).toHaveBeenCalledOnce();
  });

  it("gives a second save the record's title to restore, not the one still being saved", () => {
    const rename = vi.fn(pending);
    const field = mount(rename);
    field.edit.start();
    field.type("One");
    field.blur();
    field.edit.start();
    field.type("Two");
    field.blur();
    expect(rename.mock.calls).toEqual([
      [session, "One"],
      [session, "Two"],
    ]);
  });

  it("shows the record's title again once the save settles", async () => {
    const rename = vi.fn(() => Promise.resolve());
    const field = mount(rename);
    field.edit.start();
    field.type("One");
    field.blur();
    await new Promise((resolve) => setTimeout(resolve));
    // Saving "One" again is a change only if the title shown is back to the record's.
    field.edit.start();
    field.type("One");
    field.blur();
    expect(rename).toHaveBeenCalledTimes(2);
  });

  it("saves an open field when the page is left, and nothing when none is open", () => {
    const rename = vi.fn(pending);
    const open = mount(rename);
    open.edit.start();
    open.type("One");
    open.unmount();
    expect(rename.mock.calls).toEqual([[session, "One"]]);

    mount(rename).unmount();
    expect(rename).toHaveBeenCalledOnce();
  });
});
