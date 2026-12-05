import { describe, expect, it } from "vitest";

import type { SessionRecord } from "../types";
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

const session = (title = "Old"): SessionRecord => ({ id: "s1", title }) as SessionRecord;

const typed = (draft: string, from: TitleEdit = NO_TITLE_EDIT): TitleEdit => typeTitle(openTitleEdit("Old", from), draft);

describe("title edit", () => {
  it("opens on the title shown", () => {
    expect(openTitleEdit("Old", NO_TITLE_EDIT).field).toEqual({ draft: "Old", from: "Old" });
  });

  it("saves a trimmed change and shows it until the save settles", () => {
    const { edit, save } = commitTitleEdit(session(), typed("  Fresh  "));
    expect(save).toEqual({ title: "Fresh" });
    expect(edit.field).toBeNull();
    expect(shownTitle("Old", edit)).toBe("Fresh");
    expect(shownTitle("Old", settleTitleEdit(edit, save!))).toBe("Old");
  });

  it.each(["", "   ", "Old", "  Old "])("saves nothing for %j", (draft) => {
    const { edit, save } = commitTitleEdit(session(), typed(draft));
    expect(save).toBeNull();
    expect(edit).toEqual(NO_TITLE_EDIT);
  });

  it("saves nothing for an untouched draft whose title changed elsewhere", () => {
    expect(commitTitleEdit(session("Renamed elsewhere"), openTitleEdit("Old", NO_TITLE_EDIT)).save).toBeNull();
  });

  it("saves nothing for a draft typed as the title it has since taken", () => {
    expect(commitTitleEdit(session("Same"), typed("Same")).save).toBeNull();
  });

  it("saves once when a blur follows Enter", () => {
    const first = commitTitleEdit(session(), typed("Fresh"));
    expect(commitTitleEdit(session(), first.edit)).toEqual({ edit: first.edit, save: null });
  });

  it("saves nothing once cancelled", () => {
    const cancelled = cancelTitleEdit(typed("Fresh"));
    expect(commitTitleEdit(session(), cancelled).save).toBeNull();
    expect(typeTitle(cancelled, "late")).toBe(cancelled);
  });

  it("edits the title still being saved, and keeps the later save when the earlier settles", () => {
    const first = commitTitleEdit(session(), typed("One"));
    const reopened = openTitleEdit("Old", first.edit);
    expect(reopened.field?.draft).toBe("One");
    expect(commitTitleEdit(session(), reopened)).toEqual({ edit: first.edit, save: null });

    const second = commitTitleEdit(session(), typeTitle(reopened, "Two"));
    const settled = settleTitleEdit(second.edit, first.save!);
    expect(shownTitle("Old", settled)).toBe("Two");
    expect(shownTitle("Old", settleTitleEdit(settled, second.save!))).toBe("Old");
  });

  it("keeps the title being saved when a reopened field is cancelled", () => {
    const first = commitTitleEdit(session(), typed("One"));
    expect(shownTitle("Old", cancelTitleEdit(typed("Two", first.edit)))).toBe("One");
  });

  it("settles a save by which one it is, not by its title", () => {
    const first = commitTitleEdit(session(), typed("One"));
    const second = commitTitleEdit(session(), typed("Two", first.edit));
    const third = commitTitleEdit(session(), typed("One", second.edit));
    expect(shownTitle("Old", settleTitleEdit(third.edit, first.save!))).toBe("One");
    expect(settleTitleEdit(third.edit, first.save!)).toBe(third.edit);
  });

  it("can send the old title back while another is being saved", () => {
    const first = commitTitleEdit(session(), typed("One"));
    expect(commitTitleEdit(session(), typed("Old", first.edit)).save).toEqual({ title: "Old" });
  });

  it("reads Enter, Escape and the switcher shortcut, and none while composing", () => {
    const key = (name: string, extra = {}) =>
      titleEditKey({ key: name, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, ...extra });
    expect(key("Enter")).toBe("commit");
    expect(key("Escape")).toBe("cancel");
    expect(key("k", { metaKey: true })).toBe("yield");
    expect(key("k", { ctrlKey: true })).toBe("yield");
    expect(key("k")).toBeNull();
    expect(key("Enter", { nativeEvent: { isComposing: true } })).toBeNull();
    expect(key("Escape", { isComposing: true })).toBeNull();
    expect(key("Enter", { keyCode: 229 })).toBeNull();
  });
});
