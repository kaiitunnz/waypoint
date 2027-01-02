"use client";

import { useState, type KeyboardEvent, type ReactNode } from "react";

import { isModifiedEnterShortcut } from "@waypoint/web-core/keyboard";
import { retryWhileNotReady } from "@waypoint/web-core/pendingAskActions";
import { revealRegionProps } from "@waypoint/web-core/revealField";
import type { ApprovalAction } from "@waypoint/web-core/session/approvals";
import type { PendingAsk } from "@waypoint/web-core/types";

import { AskStatus } from "@/components/sessions/AskStatus";
import { useAskResponder } from "@/components/sessions/useAskResponder";
import { Button } from "@/components/ui/Button";
import { cx } from "@/lib/cx";
import { TextArea } from "@/components/ui/Field";
import { StatusLamp } from "@/components/ui/StatusLamp";

import { CopyButton } from "../cards/CopyButton";
import { useSessionContext } from "../SessionContext";
import styles from "./DecisionCard.module.css";

interface DecisionCardProps<Id extends string> {
  title: ReactNode;
  // Locked while a decision is in flight or just sent, so it cannot go out twice.
  pager?: (locked: boolean) => ReactNode;
  copyText: string;
  copyLabel: string;
  actions: ApprovalAction<Id>[];
  supportsNote: boolean;
  // Sends one decision; a not-ready agent is retried.
  decide: (id: Id, note: string | undefined) => Promise<void>;
  children: ReactNode;
  availability?: PendingAsk["availability"];
  // Shares the reply's phase with the ask's other surfaces.
  lockId?: string;
  locked?: boolean;
  // The body takes its full height, with no scroll cap.
  roomy?: boolean;
  // Stands where the buttons do on an ask that takes no answer from here.
  gone?: ReactNode;
}

// Every action locks while one is in flight.
export function DecisionCard<Id extends string>({
  title,
  pager,
  copyText,
  copyLabel,
  actions,
  supportsNote,
  decide,
  children,
  availability = "actionable",
  lockId,
  locked = false,
  roomy,
  gone,
}: DecisionCardProps<Id>) {
  const [noteOpen, setNoteOpen] = useState(false);
  const [note, setNote] = useState("");
  const { sessionId, openTerminal } = useSessionContext();
  const { phase, send, busy: pending, dismiss } = useAskResponder(lockId, sessionId, openTerminal);
  const sending = (id: Id) => phase.state === "sending" && phase.action === id;
  const busy = pending || locked || availability !== "actionable" || gone !== undefined;

  const run = (id: Id) => {
    if (busy) return;
    const text = note.trim() || undefined;
    void send((_host, _token, retry) => retryWhileNotReady(() => decide(id, text), retry), id);
  };
  const primary = actions.find((action) => action.primary) ?? actions[0];

  const onNoteKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (!isModifiedEnterShortcut(event)) return;
    event.preventDefault();
    if (primary) run(primary.id);
  };

  return (
    <section className={cx(styles.card, roomy && styles.roomy)} aria-label="Needs your decision" tabIndex={-1} data-decision>
      <div className={styles.head}>
        {gone === undefined ? (
          <span className={styles.lamp}>
            <StatusLamp state="needs" size="sm" flat />
          </span>
        ) : null}
        <h3 className={styles.title}>{title}</h3>
        {pager?.(pending)}
        <CopyButton text={copyText} label={copyLabel} />
      </div>
      <div className={styles.body}>{children}</div>
      {gone ?? (
        <>
          <div className={styles.foot} {...revealRegionProps}>
            {supportsNote && noteOpen ? (
              <TextArea
                autoFocus
                rows={2}
                value={note}
                disabled={busy}
                aria-label="Note"
                placeholder="Note"
                onChange={(event) => {
                  setNote(event.target.value);
                  dismiss();
                }}
                onKeyDown={onNoteKey}
              />
            ) : null}
            <div className={styles.actions}>
              {actions.map((action) => (
                <Button
                  key={action.id}
                  variant={action.primary ? "primary" : "text"}
                  size="sm"
                  disabled={busy}
                  busy={sending(action.id)}
                  onClick={() => run(action.id)}
                >
                  {sending(action.id) && action.loadingLabel ? action.loadingLabel : action.label}
                </Button>
              ))}
              {supportsNote && !noteOpen ? (
                <Button variant="text" size="sm" className={styles.end} disabled={busy} onClick={() => setNoteOpen(true)}>
                  Add note
                </Button>
              ) : null}
            </div>
          </div>
          <AskStatus availability={availability} phase={phase} />
        </>
      )}
    </section>
  );
}
