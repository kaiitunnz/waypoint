"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import { forkSession } from "@waypoint/web-core/api";
import { useForkDialog } from "@waypoint/web-core/hooks/useForkDialog";
import { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import {
  FORK_END_NOW_LABEL,
  FORK_START_LABELS,
  defaultForkStart,
  forkEndRows,
  forkPoints,
  forkStartChoices,
  forkStartMessages,
  keptForkStart,
  olderForkStarts,
  type ForkFrom,
} from "@waypoint/web-core/session/fork";
import type { ForkEnd, SessionRecord } from "@waypoint/web-core/types";

import { ActionChip } from "@/components/ui/ActionChip";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { TextInput } from "@/components/ui/Field";
import { SettingsRow, SettingsSection } from "@/components/ui/Settings";
import { handleAuthFailure } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";
import { useShellData } from "@/lib/shell-data";
import { useFailureToast } from "@/lib/useFailureToast";

import { handToFork } from "./forkHandoff";
import { ForkPicker, type PickerRow } from "./ForkPicker";
import styles from "./ForkDialog.module.css";

function quoted(text: string): string {
  return `“${oneLine(text)}”`;
}

function oneLine(text: string): string {
  return text.replace(/[`\s]+/g, " ").trim();
}

function sameEnd(a: ForkEnd | null, b: ForkEnd | null): boolean {
  if (!a || !b) return a === b;
  return a.kind === b.kind && (a.kind === "compaction" || a.sequence === (b as { sequence: number }).sequence);
}

// Chooses where a new session's copy of the conversation starts and ends.
export function ForkDialog({ session, onClose }: { session: SessionRecord; onClose: () => void }) {
  const { host, token } = useShellData();
  const router = useRouter();
  const reportFailure = useFailureToast();
  const pointer = usePointerUI();
  const source = useForkDialog(host, token, session.id, handleAuthFailure);
  // ``null`` while the person has chosen none.
  const [chosen, setChosen] = useState<ForkFrom | null>(null);
  const [end, setEnd] = useState<ForkEnd | null>(null);
  const [focus, setFocus] = useState("");
  const [picking, setPicking] = useState<"from" | "to" | null>(null);
  // A list's popover is as wide as the rows.
  const [rowWidth, setRowWidth] = useState(0);
  const [busy, setBusy] = useState(false);
  const fromTrigger = useRef<HTMLButtonElement>(null);
  const toTrigger = useRef<HTMLButtonElement>(null);
  const open = useRef(true);
  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);

  const loaded = source.loaded;
  const options = loaded?.options ?? null;
  const events = loaded?.events ?? [];
  const from = chosen === null ? defaultForkStart(options, end, events) : keptForkStart(chosen, options, end, events);
  const said = (sequence: number) => quoted(events.find((event) => event.sequence === sequence)?.text ?? "");

  const fromRows: PickerRow<ForkFrom>[] = forkStartChoices(options, end, events).map((value) => ({ value, label: FORK_START_LABELS[value] }));
  const starts: PickerRow<ForkFrom>[] = forkStartMessages(options, end, events).map((point) => ({
    value: point.sequence,
    label: oneLine(point.text),
    ts: point.ts,
  }));
  const endRows: PickerRow<ForkEnd | null>[] = [
    { value: null, label: FORK_END_NOW_LABEL },
    ...forkEndRows(events, options).map((row): PickerRow<ForkEnd | null> =>
      row.kind === "compaction"
        ? { value: { kind: "compaction" }, label: FORK_START_LABELS.compaction, ts: row.at }
        : { value: { kind: "through", sequence: row.point.sequence }, label: oneLine(row.point.text), ts: row.point.ts },
    ),
  ];

  const fromLabel = typeof from === "number" ? said(from) : FORK_START_LABELS[from];
  const toLabel = end === null ? FORK_END_NOW_LABEL : end.kind === "compaction" ? FORK_START_LABELS.compaction : said(end.sequence);
  const takesFocus = from === "summary" && options?.summary?.focus === true;
  const ready = loaded !== null && !busy;

  const submit = async () => {
    if (!ready) return;
    setBusy(true);
    try {
      const handoff = new ComposerHandoff();
      const made = await handoff.duringReplacement(session.id, pointer, () => forkSession(host, token, session.id, forkPoints(from, end, options, focus)));
      // A closed dialog leaves the person where they went.
      if (!open.current) return;
      handToFork(made.id, handoff);
      onClose();
      router.push(`/session/${made.id}`);
    } catch (error) {
      reportFailure(error, "Couldn't fork the session");
      if (open.current) setBusy(false);
    }
  };

  const pick = (list: "from" | "to", trigger: typeof fromTrigger) => {
    setRowWidth(trigger.current?.offsetWidth ?? 0);
    setPicking(list);
  };
  const picked = (trigger: typeof fromTrigger) => {
    setPicking(null);
    trigger.current?.focus();
  };

  return (
    <>
      <Dialog
        open
        onClose={onClose}
        title="Fork session"
        onSubmit={ready ? () => void submit() : undefined}
        footer={
          <div className={styles.foot}>
            <Button variant="text" onClick={onClose}>
              Cancel
            </Button>
            <Button variant="primary" disabled={!ready} busy={busy} onClick={() => void submit()}>
              {busy ? "Forking…" : "Fork"}
            </Button>
          </div>
        }
      >
        <div className={styles.body}>
          <div className={styles.rows}>
            <SettingsSection>
              <SettingsRow label="From" detail={loaded ? fromLabel : undefined} disabled={!ready} buttonRef={fromTrigger} onPress={() => pick("from", fromTrigger)} />
              {from === "nothing" ? null : (
                <SettingsRow label="Up to" detail={loaded ? toLabel : undefined} disabled={!ready} buttonRef={toTrigger} onPress={() => pick("to", toTrigger)} />
              )}
            </SettingsSection>
          </div>
          {takesFocus ? <TextInput aria-label="What to cover" placeholder="What to cover" value={focus} onChange={(event) => setFocus(event.target.value)} /> : null}
          {source.failed && !loaded ? (
            <div className={styles.failed}>
              <p className={styles.error}>{source.failed}</p>
              <ActionChip icon="refresh" onClick={source.retry}>
                Retry
              </ActionChip>
            </div>
          ) : null}
        </div>
      </Dialog>
      <ForkPicker
        open={picking === "from"}
        title="From"
        trigger={fromTrigger}
        width={rowWidth}
        rows={fromRows}
        group={{ heading: "Messages", rows: starts }}
        selected={from}
        isSame={Object.is}
        onPick={(value) => {
          setChosen(value);
          picked(fromTrigger);
        }}
        onClose={() => setPicking(null)}
        onOlder={olderForkStarts(options, end, events) ? source.older : null}
        loadingOlder={source.loadingOlder}
        error={source.failed}
      />
      <ForkPicker
        open={picking === "to"}
        title="Up to"
        trigger={toTrigger}
        width={rowWidth}
        rows={endRows}
        selected={end}
        isSame={sameEnd}
        onPick={(value) => {
          setEnd(value);
          picked(toTrigger);
        }}
        onClose={() => setPicking(null)}
        onOlder={source.older}
        loadingOlder={source.loadingOlder}
        error={source.failed}
      />
    </>
  );
}
