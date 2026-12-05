"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ChangeEvent, type FocusEvent, type KeyboardEvent, type RefObject } from "react";

import { cancelTitleEdit, commitTitleEdit, NO_TITLE_EDIT, openTitleEdit, settleTitleEdit, shownTitle, titleEditKey, typeTitle, type TitleEdit } from "../session/titleEdit";
import type { SessionRecord } from "../types";

export interface TitleEditControls {
  // The session's title, or the one being saved; null with no session.
  title: string | null;
  editing: boolean;
  start: () => void;
  // The control the field replaces. Enter, Escape and the switcher shortcut return the focus to
  // it; a blur leaves the focus where it went.
  triggerRef: RefObject<HTMLButtonElement | null>;
  inputProps: {
    value: string;
    onChange: (event: ChangeEvent<HTMLInputElement>) => void;
    onKeyDown: (event: KeyboardEvent<HTMLInputElement>) => void;
    onBlur: (event: FocusEvent<HTMLInputElement>) => void;
  };
}

// Renames a session where its title shows. `rename` settles once the server has answered and
// reports its own failure.
export function useTitleEdit(session: SessionRecord | null, rename: (session: SessionRecord, title: string) => Promise<void>): TitleEditControls {
  const [edit, setEdit] = useState(NO_TITLE_EDIT);
  // What the handlers read: a blur can follow a commit before the next render.
  const latest = useRef(edit);
  const apply = useCallback((next: TitleEdit) => {
    latest.current = next;
    setEdit(next);
  }, []);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const refocus = useRef(false);
  const editing = edit.field !== null;

  useLayoutEffect(() => {
    if (editing || !refocus.current) return;
    refocus.current = false;
    triggerRef.current?.focus();
  }, [editing]);

  const commit = () => {
    if (!session) return;
    const { edit: next, save } = commitTitleEdit(session, latest.current);
    apply(next);
    if (!save) return;
    // The record, not the title shown: a failed save restores the last title the server confirmed.
    void rename(session, save.title).finally(() => apply(settleTitleEdit(latest.current, save)));
  };

  // Navigating away unmounts the field without a blur; that is leaving it too.
  const leave = useRef(commit);
  useLayoutEffect(() => {
    leave.current = commit;
  });
  useEffect(() => () => leave.current(), []);

  return {
    title: session ? shownTitle(session.title, edit) : null,
    editing,
    start: () => {
      if (!session) return;
      refocus.current = false;
      apply(openTitleEdit(session.title, latest.current));
    },
    triggerRef,
    inputProps: {
      value: edit.field?.draft ?? "",
      onChange: (event) => apply(typeTitle(latest.current, event.target.value)),
      onKeyDown: (event) => {
        const action = titleEditKey(event);
        if (!action) return;
        // The switcher's shortcut goes on, and finds the focus on the title to return to.
        if (action !== "yield") event.preventDefault();
        refocus.current = true;
        if (action === "cancel") apply(cancelTitleEdit(latest.current));
        else commit();
      },
      onBlur: (event) => {
        // A window that loses the focus leaves it on the field; that is not leaving the field.
        if (event.currentTarget.ownerDocument.activeElement === event.currentTarget) return;
        commit();
      },
    },
  };
}
