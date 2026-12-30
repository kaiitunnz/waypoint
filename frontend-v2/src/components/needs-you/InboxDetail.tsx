"use client";

import { useCallback, useMemo, useRef, useState } from "react";

import { gateView, isGateAnswered, type BoardGate } from "@waypoint/web-core/board";
import { useInboxItem } from "@waypoint/web-core/hooks/useInboxItem";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { formatInboxTime, requiredAnswersLeft } from "@waypoint/web-core/inbox";
import { inboxPictures } from "@waypoint/web-core/pictures";
import type { InboxAttachmentBlock, InboxBlock, InboxItem } from "@waypoint/web-core/types";

import { SessionContextProvider } from "@/components/session/SessionContext";
import { SourceLine } from "@/components/sessions/SourceLine";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Icon } from "@/components/ui/Icon";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { useOpenPictures } from "@/components/viewer/PictureViewerProvider";
import { cx } from "@/lib/cx";
import { handleAuthFailure } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";
import { useShellData } from "@/lib/shell-data";
import { useFailureToast } from "@/lib/useFailureToast";

import { DetailFrame, DetailState } from "./DetailFrame";
import { GateLinks } from "./GateLinks";
import { InboxBlockView } from "./InboxBlock";
import { InboxPictures } from "./InboxPictures";
import { useNeedsYou } from "./NeedsYouContext";
import { SourceGlyph } from "./SourceGlyph";
import { useDetailContext } from "./useDetailContext";
import styles from "./InboxDetail.module.css";

function GateStrip({ gate }: { gate: BoardGate }) {
  return (
    <div className={styles.gate}>
      <Icon name="board" size={14} />
      <span className={styles.gateKind}>{gateView(gate.ticket).gate}</span>
      {isGateAnswered(gate) ? <span>Answered</span> : null}
      <span className={styles.gateTitle}>{gate.ticket.title}</span>
      <GateLinks gate={gate} linkClass={styles.gateLink} />
    </div>
  );
}

// Runs of attachment blocks read as one group of files.
function groupBlocks(blocks: InboxBlock[]): InboxBlock[][] {
  const groups: InboxBlock[][] = [];
  for (const block of blocks) {
    const last = groups[groups.length - 1];
    if (block.type === "attachment" && last?.[0].type === "attachment") last.push(block);
    else groups.push([block]);
  }
  return groups;
}

const isPicture = (block: InboxBlock): block is InboxAttachmentBlock => block.type === "attachment" && block.ref.kind === "image";

function Blocks({ item }: { item: InboxItem }) {
  const { host, token } = useShellData();
  const open = useOpenPictures();
  // What each picture shows, for the viewer to draw while an original loads.
  const shown = useRef(new Map<string, string>());
  // All the item's pictures, in order, each known by its block.
  const view = (blockId: string) => {
    const entries = item.blocks.filter(isPicture).map((block) => ({ key: block.id, ref: block.ref }));
    const pictures = inboxPictures(entries, host, token).map((picture) => ({ ...picture, previewUrl: shown.current.get(picture.key) }));
    open(
      pictures,
      pictures.findIndex((picture) => picture.key === blockId),
    );
  };
  const show = (blockId: string, url: string | null) => {
    if (url) shown.current.set(blockId, url);
    else shown.current.delete(blockId);
  };
  return (
    <div className={styles.blocks}>
      {groupBlocks(item.blocks).map((group) => {
        const pictures = group.filter(isPicture);
        const others = group.filter((block) => !isPicture(block));
        return (
          <div key={group[0].id} className={styles.group}>
            {group[0].type === "attachment" && group.length > 1 ? <p className={styles.files}>{group.length} files</p> : null}
            {pictures.length > 0 ? <InboxPictures item={item} blocks={pictures} onView={view} onShown={show} /> : null}
            {others.length > 0 ? (
              <div className={cx(group.length > 1 && styles.grid)}>
                {others.map((block) => (
                  <InboxBlockView key={block.id} item={item} block={block} />
                ))}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

export function InboxDetail({ id }: { id: string }) {
  const { host, token, gates } = useShellData();
  const { leave } = useNeedsYou();
  const pointer = usePointerUI();
  const now = useServerNow(30_000);
  const toastFailure = useFailureToast();
  const onRemoveError = useCallback((reason: unknown) => toastFailure(reason, "Could not delete"), [toastFailure]);
  const { item, gone, error, socketOpens, remove } = useInboxItem({
    host,
    token,
    itemId: id,
    onAuthFailure: handleAuthFailure,
    onRemoveError,
  });
  const [confirming, setConfirming] = useState(false);
  const gate = gates?.find((entry) => entry.item?.id === id);
  // No session behind inbox text, so its paths stay text.
  const detail = useDetailContext("", "", item?.from_label ?? "Agent");
  // A picture that failed to load is tried again once the item's socket reopens.
  const context = useMemo(() => ({ ...detail, socketOpens }), [detail, socketOpens]);

  if (gone) return <DetailState title="This item was deleted." />;
  if (error) return <DetailState title={error} />;
  if (!item) return <DetailState title="Loading…" />;

  const left = requiredAnswersLeft(item);
  const resolved = item.status === "resolved";
  const source = (
    <SourceLine
      lead={<SourceGlyph icon="mail" done={resolved} />}
      name={item.from_label ?? "unknown"}
      kind="Inbox"
      time={pointer ? undefined : <time dateTime={item.created_at}>{formatInboxTime(item.created_at, now)}</time>}
    />
  );

  return (
    <DetailFrame source={source} sessionId={item.from_session_id || undefined} onDelete={() => setConfirming(true)}>
      <h1 className={styles.subject}>{item.subject}</h1>
      <div className={styles.meta}>
        <span className={cx(styles.status, !resolved && styles.waiting)}>
          <StatusLamp state={resolved ? "idle" : "needs"} size="sm" flat />
          {resolved ? "Resolved" : "Open"}
        </span>
        <span>{item.read_at ? "Read" : "Unread"}</span>
        {pointer ? <time dateTime={item.created_at}>{formatInboxTime(item.created_at, now)}</time> : null}
        {left > 0 && !resolved ? <span>{left} answer{left > 1 ? "s" : ""} needed</span> : null}
      </div>
      {gate ? <GateStrip gate={gate} /> : null}
      <SessionContextProvider value={context}>
        <Blocks item={item} />
      </SessionContextProvider>
      <ConfirmDialog
        open={confirming}
        title="Delete inbox item?"
        detail="This cannot be undone."
        confirmLabel="Delete"
        onClose={() => setConfirming(false)}
        onConfirm={async () => {
          if (await remove()) leave();
        }}
      />
    </DetailFrame>
  );
}
