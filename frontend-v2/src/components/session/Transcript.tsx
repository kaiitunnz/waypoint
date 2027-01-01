"use client";

import { Fragment, useEffect, useMemo, type MouseEvent, type ReactNode } from "react";

import { isWorkingStatus } from "@waypoint/web-core/sessionPresentation";
import type { PendingSend } from "@waypoint/web-core/hooks/useOptimisticSends";
import { turnStartSequence, type TranscriptTurn } from "@waypoint/web-core/session/turns";
import { placeUnsent } from "@waypoint/web-core/session/unsentStore";
import type { SessionStatus } from "@waypoint/web-core/types";

import { ActionChip } from "@/components/ui/ActionChip";
import { Icon } from "@/components/ui/Icon";
import { useTextFileOpen } from "@/components/files/TextFileProvider";
import { useViewerOpen } from "@/components/viewer/PictureViewerProvider";

import { EmptyTranscript } from "./EmptyTranscript";
import { PendingTurn } from "./PendingTurn";
import { TranscriptHoldProvider } from "./SessionContext";
import styles from "./Transcript.module.css";
import { TurnView } from "./TurnView";
import { UnsentTurn, type TranscriptUnsent } from "./UnsentTurn";
import { useTranscriptScroll } from "./useTranscriptScroll";
import { WorkingRow, type WorkingTurn } from "./WorkingRow";

interface TranscriptProps {
  turns: TranscriptTurn[];
  status: SessionStatus | null;
  loading: boolean;
  hasOlder: boolean;
  loadingOlder: boolean;
  onLoadOlder: () => void;
  hiddenCount: number;
  onShowAll: () => void;
  // A change sends the view back to the end.
  jumps: number;
  // Told when the view starts or stops following the end. Must be stable.
  onFollow: (following: boolean) => void;
  pending: PendingSend[];
  // Messages that did not go out, each kept after what it was sent after.
  unsent: TranscriptUnsent;
  // Counts what the person sends from this screen.
  sends: number;
  // The running turn, shown in a row at the transcript's end.
  runningTurn: WorkingTurn | null;
  // A question card to scroll to and mark; `seq` makes a repeat a new request.
  reveal?: { toolUseId: string; seq: number } | null;
  // Whether the card was on the page.
  onRevealed?: (found: boolean) => void;
  // Shown in place of the turns and the empty state, while nothing has been said.
  opening?: ReactNode;
}

// Frames to wait for a card that is still rendering.
const REVEAL_FRAMES = 60;
const FLASH_MS = 2000;
// One array, so an opening does not read as new turns.
const NO_TURNS: TranscriptTurn[] = [];

export function Transcript({
  turns: conversation,
  status,
  loading,
  hasOlder,
  loadingOlder,
  onLoadOlder,
  hiddenCount: hidden,
  onShowAll,
  jumps,
  onFollow,
  pending,
  unsent,
  sends,
  runningTurn,
  reveal,
  onRevealed,
  opening,
}: TranscriptProps) {
  const turns = opening ? NO_TURNS : conversation;
  const hiddenCount = opening ? 0 : hidden;
  const viewerOpen = useViewerOpen();
  const textFileOpen = useTextFileOpen();
  const covered = viewerOpen || textFileOpen;
  const {
    scroller,
    content,
    messages,
    log,
    away,
    onScroll,
    hold,
    jumpToEnd,
    reveal: bringIntoView,
  } = useTranscriptScroll(turns, sends, { covered, jumps, onFollow });

  useEffect(() => {
    if (!reveal) return;
    let frame = 0;
    let attempts = 0;
    const find = () => {
      const card = scroller.current?.querySelector<HTMLElement>(`[data-ask-tool-use-id="${CSS.escape(reveal.toolUseId)}"]`);
      if (card) {
        bringIntoView(card);
        card.removeAttribute("data-flash");
        // A reflow restarts the animation for a card already marked.
        void card.offsetWidth;
        card.setAttribute("data-flash", "");
        setTimeout(() => card.removeAttribute("data-flash"), FLASH_MS);
        onRevealed?.(true);
        return;
      }
      attempts += 1;
      if (attempts > REVEAL_FRAMES) onRevealed?.(false);
      else frame = requestAnimationFrame(find);
    };
    frame = requestAnimationFrame(find);
    return () => cancelAnimationFrame(frame);
  }, [reveal, scroller, bringIntoView, onRevealed]);
  // The view stays where it is, as for a fold opened, until the person returns to the end.
  const loadOlder = (event: MouseEvent<HTMLElement>) => {
    hold(event.currentTarget, false);
    onLoadOlder();
  };
  const working = isWorkingStatus(status);
  const placed = useMemo(() => placeUnsent(turns.map(turnStartSequence), unsent.messages), [turns, unsent.messages]);
  const unsentAt = (index: number) => {
    const messages = placed.get(index);
    return messages ? <UnsentTurn messages={messages} unsent={unsent} /> : null;
  };
  // Every fold control carries aria-expanded; captured here, before the fold changes.
  const onFold = (event: MouseEvent) => {
    const toggle = (event.target as Element).closest("[aria-expanded]");
    if (toggle) hold(toggle, toggle.getAttribute("aria-expanded") === "true");
  };

  return (
    <div className={styles.frame}>
      <div ref={scroller} className={styles.scroller} onScroll={onScroll} onClickCapture={onFold}>
        <div ref={content} className={styles.col}>
          <TranscriptHoldProvider value={hold}>
            <div ref={messages} className={styles.messages}>
              {hasOlder ? (
                <div className={styles.older}>
                  <ActionChip icon="chevron-up" onClick={loadOlder} aria-disabled={loadingOlder}>
                    {loadingOlder ? "Loading older messages…" : "Load older messages"}
                  </ActionChip>
                </div>
              ) : null}
              <div ref={log} className={styles.turns} role="log" aria-label="Transcript">
                {turns.map((turn, index) => (
                  <Fragment key={turn.key}>
                    {unsentAt(index)}
                    <TurnView turn={turn} working={working && index === turns.length - 1} />
                  </Fragment>
                ))}
                {unsentAt(turns.length)}
              </div>
              {pending.length > 0 ? <PendingTurn messages={pending} /> : null}
              <WorkingRow turn={runningTurn} />
              {/* The working row already says the agent is at work. */}
              {!loading && turns.length === 0 && pending.length === 0 && unsent.messages.length === 0 && (hiddenCount > 0 || !runningTurn) ? (
                opening ?? <EmptyTranscript status={status} hiddenCount={hiddenCount} onShowAll={onShowAll} />
              ) : null}
            </div>
          </TranscriptHoldProvider>
        </div>
      </div>
      {away ? (
        <button type="button" className={styles.jump} onClick={jumpToEnd}>
          <Icon name="arrow-down" size={16} />
          Jump to latest
        </button>
      ) : null}
    </div>
  );
}
