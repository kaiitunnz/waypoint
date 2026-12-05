import { isComposingKeyEvent, isSwitcherShortcut } from "../keyboard";
import { renameTarget } from "../sessionActions";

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
  return { ...edit, field: null };
}

// A closed field saves nothing, so a blur after Enter sends once. An untouched draft saves
// nothing, so a rename made elsewhere stands.
export function commitTitleEdit(title: string, edit: TitleEdit): { edit: TitleEdit; save: { title: string } | null } {
  const { field } = edit;
  if (!field) return { edit, save: null };
  const target =
    field.draft.trim() === field.from.trim() ? null : renameTarget({ title: shownTitle(title, edit) }, field.draft);
  const save = target === null ? null : { title: target };
  return { edit: { field: null, saving: save ?? edit.saving }, save };
}

// By identity: two saves can carry the same title.
export function settleTitleEdit(edit: TitleEdit, save: { title: string }): TitleEdit {
  return edit.saving === save ? { ...edit, saving: null } : edit;
}

type TitleKeyEvent = Parameters<typeof isSwitcherShortcut>[0] & { keyCode?: number };

// Safari sends the Enter that ends a composition after it, with key code 229. "yield": the field
// saves and the key goes on to the switcher.
export function titleEditKey(event: TitleKeyEvent): "commit" | "cancel" | "yield" | null {
  if (isComposingKeyEvent(event) || event.keyCode === 229) return null;
  if (isSwitcherShortcut(event)) return "yield";
  if (event.key === "Enter") return "commit";
  if (event.key === "Escape") return "cancel";
  return null;
}
