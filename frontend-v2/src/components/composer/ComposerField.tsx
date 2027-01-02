"use client";

import { useCallback, useEffect, useId, useRef, type ChangeEvent, type ClipboardEvent, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";

import { insertTrigger, useCommandCompletions } from "@waypoint/web-core/composer-completions";
import { attachFromPaste } from "@waypoint/web-core/fileDrop";
import { useFileMentions } from "@waypoint/web-core/hooks/use-file-mentions";
import { useAttachments } from "@waypoint/web-core/hooks/useAttachments";
import { useFileDragVisible } from "@waypoint/web-core/hooks/useFileDragVisible";
import { useSessionDraft } from "@waypoint/web-core/hooks/useSessionDraft";
import { isFocusComposerShortcut, OVERLAY_SELECTOR } from "@waypoint/web-core/keyboard";
import type { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import {
  shellCommandOf,
  shellDraftOf,
  shellFieldAfterEdit,
  shellFieldAfterKey,
  shellFieldFromDraft,
} from "@waypoint/web-core/session/shellMode";
import type { SessionAttachment, SessionRecord } from "@waypoint/web-core/types";

import { useToast } from "@/components/ui/Toast";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import { AttachmentTray } from "./AttachmentTray";
import styles from "./Composer.module.css";
import { DropOverlay } from "./DropOverlay";
import { ScheduleMessageDialog } from "./ScheduleMessageDialog";
import { SessionFilesDialog } from "./SessionFilesDialog";
import { CommandMenu, MentionMenu, suggestionId } from "./SuggestionMenu";
import { useFieldHandoff } from "./useFieldHandoff";

interface FieldOptions {
  sessionId: string;
  attachmentsEnabled: boolean;
  // `/` and `$` completions.
  commands: boolean;
  // `./` completions.
  paths: boolean;
  // `@` mentions of the session's files.
  mentions: boolean;
  // The session runs shell commands: a `!` at the start of the field is shell mode.
  shells: boolean;
  // False where `/new` and `/fork` go to the agent as text.
  controlCommands: boolean;
  // The name the unsent text is kept under, or null for the session's own.
  draftName: string | null;
  // Where the screen behind the field can be replaced: what it hands to the next field.
  handoff?: ComposerHandoff;
  // The box is folded; `unfold` opens it. The `/` shortcut unfolds it before taking the focus.
  folded?: boolean;
  unfold?: () => void;
}

// A composer's text field with its attachments, completions and mentions. It opens with the
// session's unsent text, which is kept on this device while the field holds it.
export function useComposerField({
  sessionId,
  attachmentsEnabled,
  commands,
  paths,
  mentions: mentionsEnabled,
  shells,
  controlCommands,
  draftName,
  handoff,
  folded = false,
  unfold,
}: FieldOptions) {
  const { host, token } = useShellData();
  const { toast } = useToast();
  const stored = useSessionDraft(host, sessionId, draftName);
  const { draft, setDraft } = stored;
  // Shell mode is the `!` the field starts with, so the unsent draft keeps it. The field shows the
  // command without it.
  const shellField = shellFieldFromDraft(draft, shells);
  const field = useRef<HTMLTextAreaElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const menuId = useId();

  const reportError = useCallback(
    (message: string) => {
      if (message) toast({ message, tone: "error" });
    },
    [toast],
  );
  const attachments = useAttachments({ host, token, sessionId, onError: reportError });
  const filesWaiting = attachments.items.length > 0;
  useEffect(() => {
    handoff?.reportFiles(filesWaiting);
    return () => handoff?.reportFiles(false);
  }, [handoff, filesWaiting]);
  const completions = useCommandCompletions({
    host,
    token,
    sessionId,
    draft,
    setDraft,
    enabled: commands && !shellField.shell,
    pathEnabled: paths && !shellField.shell,
    controlCommands,
    textareaRef: field,
  });
  const mentions = useFileMentions({
    host,
    token,
    sessionId,
    draft,
    setDraft,
    enabled: mentionsEnabled && !shellField.shell,
    onReference: attachments.referenceExisting,
    textareaRef: field,
  });

  // Where the highlight is while a menu is open: the keys act on it from the field.
  const highlighted = mentions.open ? mentions.activeIndex : completions.suggestionsOpen ? completions.activeIndex : null;

  // `/` moves the focus to the box from anywhere on the session page that is not typing and has
  // nothing open over it; a folded box unfolds first.
  useEffect(() => {
    function onKeyDown(event: globalThis.KeyboardEvent) {
      const node = field.current;
      if (!node) return;
      const overlayOpen = document.querySelector(OVERLAY_SELECTOR) !== null;
      if (!isFocusComposerShortcut(event, event.target, { overlayOpen, boxDisabled: node.disabled })) return;
      event.preventDefault();
      if (folded) {
        unfold?.();
        requestAnimationFrame(() => field.current?.focus({ preventScroll: true }));
      } else {
        node.focus({ preventScroll: true });
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [field, folded, unfold]);

  return {
    sessionId,
    handoff,
    attachmentsEnabled,
    draft,
    setDraft,
    shell: shellField.shell,
    shellCommand: shellCommandOf(shellField),
    text: shellField.text,
    onEdit: (value: string) => setDraft(shellDraftOf(shellFieldAfterEdit(shellField, value, shells))),
    // True when the key changed the mode.
    handleShellKey: (event: KeyboardEvent<HTMLTextAreaElement>) => {
      const next = shellFieldAfterKey(shellField, event.key);
      if (next === null) return false;
      event.preventDefault();
      setDraft(shellDraftOf(next));
      return true;
    },
    enterShell: () => {
      if (!shellField.shell) setDraft(shellDraftOf({ shell: true, text: shellField.text }));
      field.current?.focus();
    },
    holdDraft: stored.hold,
    releaseDraft: stored.release,
    field,
    fileInput,
    menuId,
    attachments,
    completions,
    mentions,
    highlighted,
    reportError,
    // True when an open menu took the key.
    handleMenuKey: (event: KeyboardEvent<HTMLTextAreaElement>) =>
      mentions.handleKey(event) || completions.handleSuggestionKey(event),
    onPaste: (event: ClipboardEvent<HTMLTextAreaElement>) => {
      if (!attachmentsEnabled || shellField.shell) return;
      attachFromPaste(event, attachments.addFiles);
    },
    insert: (trigger: "/" | "@") => {
      const node = field.current;
      if (!node) return;
      const next = insertTrigger(draft, node.selectionStart ?? draft.length, trigger);
      setDraft(next.draft);
      // Inside the tap, so a phone opens its keyboard.
      node.focus();
      requestAnimationFrame(() => {
        node.setSelectionRange(next.caret, next.caret);
        // The completion hooks follow the caret by its events.
        node.dispatchEvent(new Event("select"));
      });
    },
  };
}

export type ComposerFieldState = ReturnType<typeof useComposerField>;

interface ComposerInputProps {
  field: ComposerFieldState;
  placeholder: string;
  label: string;
  disabled: boolean;
  onKeyDown: (event: KeyboardEvent<HTMLTextAreaElement>) => void;
}

export function ComposerInput({ field, placeholder, label, disabled, onKeyDown }: ComposerInputProps) {
  const { field: ref, shell, text, onEdit, onPaste, highlighted, menuId, handoff, sessionId } = field;
  useFieldHandoff(ref, handoff, sessionId, disabled);
  return (
    <div className={styles.fieldBox}>
      {shell ? (
        <span className={styles.shellMark} aria-hidden="true">
          !
        </span>
      ) : null}
      <textarea
        ref={ref}
        className={cx(styles.field, shell && styles.shellField)}
        rows={1}
        value={text}
        disabled={disabled}
        placeholder={shell ? "Command" : placeholder}
        aria-label={shell ? "Command" : label}
        aria-controls={highlighted === null ? undefined : menuId}
        aria-activedescendant={highlighted === null ? undefined : suggestionId(menuId, highlighted)}
        // A command is not text to correct.
        spellCheck={shell ? false : undefined}
        autoCapitalize={shell ? "off" : undefined}
        autoCorrect={shell ? "off" : undefined}
        onChange={(event) => onEdit(event.target.value)}
        onKeyDown={onKeyDown}
        onPaste={onPaste}
      />
    </div>
  );
}

interface ComposerTrayProps {
  field: ComposerFieldState;
  locked: boolean;
  // For a control about to remove itself.
  keepFocus?: () => void;
}

export function ComposerTray({ field: { attachments, shell }, locked, keepFocus }: ComposerTrayProps) {
  // A command carries no files; the tray keeps them for the next message.
  if (!attachments.hasItems || shell) return null;
  return (
    <div className={styles.tray}>
      <AttachmentTray
        items={attachments.items}
        onRemove={(localId) => {
          keepFocus?.();
          attachments.remove(localId);
        }}
        onRetry={(localId) => {
          keepFocus?.();
          attachments.retry(localId);
        }}
        onClear={() => {
          keepFocus?.();
          attachments.discardAll();
        }}
        locked={locked}
      />
    </div>
  );
}

// The completion and mention menus, above the field.
export function ComposerMenus({ field }: { field: ComposerFieldState }) {
  const { host, token } = useShellData();
  const { completions, mentions, menuId } = field;
  return (
    <>
      {completions.suggestionsOpen ? (
        <CommandMenu
          id={menuId}
          suggestions={completions.suggestions}
          listRef={completions.listRef}
          activeIndex={completions.activeIndex}
          itemRefs={completions.itemRefs}
          onApply={completions.applySuggestion}
          onHover={completions.setActiveIndex}
        />
      ) : null}
      {mentions.open ? (
        <MentionMenu
          id={menuId}
          host={host}
          token={token}
          sessionId={field.sessionId}
          mentions={mentions.mentions}
          activeIndex={mentions.activeIndex}
          itemRefs={mentions.itemRefs}
          onApply={mentions.apply}
          onHover={mentions.setActiveIndex}
        />
      ) : null}
    </>
  );
}

interface ComposerDialogsProps {
  field: ComposerFieldState;
  session: SessionRecord | null;
  // The session takes no input.
  disabled: boolean;
  // A stopped session cannot queue a message for when it is idle.
  exited: boolean;
  // A send is in flight.
  locked: boolean;
  filesOpen: boolean;
  onFilesOpenChange: (open: boolean) => void;
  scheduleOpen: boolean;
  onScheduleOpenChange: (open: boolean) => void;
  onScheduled: () => void;
  // The conversation, where a file dropped anywhere attaches.
  dropRoot: HTMLElement | null;
  // Runs before a file from outside the composer lands in the tray.
  onReveal?: () => void;
}

// The file picker, the session files and schedule dialogs, and the drop target.
export function ComposerDialogs({
  field,
  session,
  disabled,
  exited,
  locked,
  filesOpen,
  onFilesOpenChange,
  scheduleOpen,
  onScheduleOpenChange,
  onScheduled,
  dropRoot,
  onReveal,
}: ComposerDialogsProps) {
  const { host, token } = useShellData();
  const dragging = useFileDragVisible();
  const { attachments, attachmentsEnabled, shell, sessionId, draft, fileInput } = field;
  const addFiles = (files: File[]) => {
    onReveal?.();
    attachments.addFiles(files);
  };
  const reference = (file: SessionAttachment) => {
    onReveal?.();
    attachments.referenceExisting(file);
  };
  const onFilesPicked = (event: ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files ? Array.from(event.target.files) : [];
    if (files.length) attachments.addFiles(files);
    event.target.value = "";
  };

  return (
    <>
      {attachmentsEnabled ? (
        <>
          <input
            ref={fileInput}
            type="file"
            multiple
            hidden
            onChange={onFilesPicked}
            aria-hidden="true"
            tabIndex={-1}
          />
          <SessionFilesDialog
            host={host}
            token={token}
            sessionId={sessionId}
            open={filesOpen}
            onClose={() => onFilesOpenChange(false)}
            onReference={reference}
            referencedIds={attachments.attachedIds}
            onDeleted={attachments.release}
            locked={locked}
          />
        </>
      ) : null}
      {scheduleOpen ? (
        <ScheduleMessageDialog
          host={host}
          token={token}
          sessionId={sessionId}
          initialText={draft}
          canQueue={!exited}
          onClose={() => onScheduleOpenChange(false)}
          onScheduled={onScheduled}
        />
      ) : null}
      {dragging && dropRoot
        ? createPortal(
            <DropOverlay
              blocked={
                shell
                  ? "A command takes no attachments"
                  : !attachmentsEnabled
                    ? "This session doesn't accept attachments"
                    : disabled
                      ? "This session has exited"
                      : null
              }
              sessionTitle={session?.title ?? "this session"}
              onFiles={addFiles}
            />,
            dropRoot,
          )
        : null}
    </>
  );
}
