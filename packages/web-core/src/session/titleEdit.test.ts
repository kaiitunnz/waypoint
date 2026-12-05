import { describe, expect, it } from "vitest";

import {
  cancelTitleEdit,
  commitTitleEdit,
  NO_TITLE_EDIT,
  openTitleEdit,
  settleTitleEdit,
  shownTitle,
  titleEditKey,
  typeTitle,
  type TitleEdit,
} from "./titleEdit";

const typed = (draft: string, from: TitleEdit = NO_TITLE_EDIT): TitleEdit => typeTitle(openTitleEdit("Old", from), draft);

describe("title edit", () => {
  it("opens on the title shown", () => {
    expect(openTitleEdit("Old", NO_TITLE_EDIT).field).toEqual({ draft: "Old", from: "Old" });
  });

  it("saves a trimmed change and shows it until the save settles", () => {
    const { edit, save } = commitTitleEdit("Old", typed("  Fresh  "));
    expect(save).toEqual({ title: "Fresh" });
    expect(edit.field).toBeNull();
    expect(shownTitle("Old", edit)).toBe("Fresh");
    expect(shownTitle("Old", settleTitleEdit(edit, save!))).toBe("Old");
  });

  it.each(["   ", "  Old "])("saves nothing for %j", (draft) => {
    const { edit, save } = commitTitleEdit("Old", typed(draft));
    expect(save).toBeNull();
    expect(edit).toEqual(NO_TITLE_EDIT);
  });

  it("saves nothing for an untouched draft whose title changed elsewhere", () => {
    expect(commitTitleEdit("Renamed elsewhere", openTitleEdit("Old", NO_TITLE_EDIT)).save).toBeNull();
  });

  it("saves nothing for a draft typed as the title it has since taken", () => {
    expect(commitTitleEdit("Same", typed("Same")).save).toBeNull();
  });

  it("saves nothing once cancelled", () => {
    const cancelled = cancelTitleEdit(typed("Fresh"));
    expect(commitTitleEdit("Old", cancelled).save).toBeNull();
    expect(typeTitle(cancelled, "late")).toBe(cancelled);
  });

  it("edits the title still being saved", () => {
    const first = commitTitleEdit("Old", typed("One"));
    const reopened = openTitleEdit("Old", first.edit);
    expect(reopened.field?.draft).toBe("One");
    expect(commitTitleEdit("Old", reopened)).toEqual({ edit: first.edit, save: null });
  });

  it("keeps the title being saved when a reopened field is cancelled", () => {
    const first = commitTitleEdit("Old", typed("One"));
    expect(shownTitle("Old", cancelTitleEdit(typed("Two", first.edit)))).toBe("One");
  });

  it("settles a save by which one it is, not by its title", () => {
    const first = commitTitleEdit("Old", typed("One"));
    const second = commitTitleEdit("Old", typed("Two", first.edit));
    const third = commitTitleEdit("Old", typed("One", second.edit));
    expect(shownTitle("Old", settleTitleEdit(third.edit, first.save!))).toBe("One");
    expect(settleTitleEdit(third.edit, first.save!)).toBe(third.edit);
  });

  it("can send the old title back while another is being saved", () => {
    const first = commitTitleEdit("Old", typed("One"));
    expect(commitTitleEdit("Old", typed("Old", first.edit)).save).toEqual({ title: "Old" });
  });

  it("reads Enter, Escape and the switcher shortcut, and none while composing", () => {
    const key = (name: string, extra = {}) =>
      titleEditKey({ key: name, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, ...extra });
    expect(key("Enter")).toBe("commit");
    expect(key("Escape")).toBe("cancel");
    expect(key("k", { ctrlKey: true })).toBe("yield");
    expect(key("k")).toBeNull();
    expect(key("Enter", { nativeEvent: { isComposing: true } })).toBeNull();
    expect(key("Escape", { isComposing: true })).toBeNull();
    expect(key("Enter", { keyCode: 229 })).toBeNull();
  });
});
