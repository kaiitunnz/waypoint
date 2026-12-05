import { isComposingKeyEvent, isSwitcherShortcut } from "../keyboard";
import { renameTarget } from "../sessionActions";
import type { SessionRecord } from "../types";

// A title renamed in place: the open field, and a saved title the server has not answered.
export interface TitleEdit {
  // `from` is the title the field opened with.
  field: { draft: string; from: string } | null;
  // Shown in the title's place until the save settles.
  saving: { title: string } | null;
}

export const NO_TITLE_EDIT: TitleEdit = { field: null, saving: null };

export function shownTitle(title: string, edit: TitleEdit): string {
  return edit.saving?.title ?? title;
}

export function openTitleEdit(title: string, edit: TitleEdit): TitleEdit {
  const from = shownTitle(title, edit);
  return { ...edit, field: { draft: from, from } };
}

export function typeTitle(edit: TitleEdit, draft: string): TitleEdit {
  return edit.field ? { ...edit, field: { ...edit.field, draft } } : edit;
}

export function cancelTitleEdit(edit: TitleEdit): TitleEdit {
  return edit.field ? { ...edit, field: null } : edit;
}

// Closes the field; `save` is the title to send, or null. A closed field saves nothing, so a blur
// after Enter does not save twice. A draft left as the field opened it saves nothing either, so a
// rename made elsewhere meanwhile stands.
export function commitTitleEdit(session: SessionRecord, edit: TitleEdit): { edit: TitleEdit; save: { title: string } | null } {
  const { field } = edit;
  if (!field) return { edit, save: null };
  const title =
    field.draft.trim() === field.from.trim()
      ? null
      : renameTarget({ ...session, title: shownTitle(session.title, edit) }, field.draft);
  const save = title === null ? null : { title };
  return { edit: { field: null, saving: save ?? edit.saving }, save };
}

// A save that a later one replaced leaves that one shown.
export function settleTitleEdit(edit: TitleEdit, save: { title: string }): TitleEdit {
  return edit.saving === save ? { ...edit, saving: null } : edit;
}

type TitleKeyEvent = Parameters<typeof isSwitcherShortcut>[0] & { keyCode?: number };

// Enter saves and Escape cancels, except while an input method is composing. Safari reports the Enter
// that ends a composition after it, with key code 229. "yield" is the switcher's shortcut: the field
// saves and the key goes on.
export function titleEditKey(event: TitleKeyEvent): "commit" | "cancel" | "yield" | null {
  if (isComposingKeyEvent(event) || event.keyCode === 229) return null;
  if (isSwitcherShortcut(event)) return "yield";
  if (event.key === "Enter") return "commit";
  if (event.key === "Escape") return "cancel";
  return null;
}
