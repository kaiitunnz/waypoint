// Shell mode of the composer: the field takes a command to run, not a message.
// The draft holds the mode as its leading `!`; a `ShellField` is the draft read
// as a mode and the command after its `!`.

export interface ShellField {
  shell: boolean;
  text: string;
}

const SHELL_MARK = "!";

const EMPTY_SHELL_FIELD: ShellField = { shell: false, text: "" };

// The field after its text was edited to `next`. A `!` at the start of the field,
// typed or pasted, turns shell mode on where the session offers commands and
// takes the `!` out of the text; anywhere else it is text. So on such a session
// no message starts with a `!`: a leading one is always the mode.
export function shellFieldAfterEdit(field: ShellField, next: string, offered: boolean): ShellField {
  if (!field.shell && offered && next.startsWith(SHELL_MARK)) {
    return { shell: true, text: next.slice(SHELL_MARK.length) };
  }
  return { shell: field.shell, text: next };
}

// Backspace on an empty field leaves shell mode; so does Escape, which keeps
// what was typed as text, except text that starts with a `!`, which would read
// back as the mode. Null for any other key, and for a field not in shell mode.
export function shellFieldAfterKey(field: ShellField, key: string): ShellField | null {
  if (!field.shell) return null;
  if (key === "Backspace" && field.text === "") return EMPTY_SHELL_FIELD;
  if (key === "Escape" && !field.text.startsWith(SHELL_MARK)) return { shell: false, text: field.text };
  return null;
}

// What the unsent-text draft holds: the mode is the `!` before the command, as
// it is typed.
export function shellDraftOf(field: ShellField): string {
  return field.shell ? `${SHELL_MARK}${field.text}` : field.text;
}

// The field a stored draft restores.
export function shellFieldFromDraft(draft: string, offered: boolean): ShellField {
  return shellFieldAfterEdit(EMPTY_SHELL_FIELD, draft, offered);
}

// The command the field would run, trimmed, else null.
export function shellCommandOf(field: ShellField): string | null {
  if (!field.shell) return null;
  const command = field.text.trim();
  return command === "" ? null : command;
}
