import type { ReactNode } from "react";

import { splitImages } from "@waypoint/web-core/attachments";
import type { AttachmentSpec } from "@waypoint/web-core/types";

import { cx } from "@/lib/cx";

import { Attachments } from "./Attachments";
import styles from "./Bubble.module.css";
import { CopyButton } from "./CopyButton";
import { EventTime } from "./EventTime";
import { Markdown } from "./Markdown";
import { Pictures } from "./Pictures";
import { useMessageMenu } from "./useMessageMenu";

interface BubbleProps {
  tone: "agent" | "user";
  // The first agent bubble of a turn has the sharp origin corner; a user bubble always does.
  first?: boolean;
  text?: string;
  ts: string;
  // What the copy button copies, when it differs from `text`.
  copy?: string;
  attachments?: AttachmentSpec[];
  pending?: boolean;
  // The message's event, where it can have a menu of its own.
  sequence?: number;
  children?: ReactNode;
}

// A message. The time and copy button sit inside its bubble, on the last line when it
// fits; otherwise on a row of their own. Its pictures stand outside the bubble, above the
// human's and below an agent's; with nothing else to say, only the time goes with them.
export function Bubble({ tone, first, text, ts, copy, attachments = [], pending, sequence, children }: BubbleProps) {
  const { forks, busy, moving, moves, reveal, button, menu } = useMessageMenu({ sequence, own: tone === "user", text, pending });
  const { images, others } = splitImages(attachments);
  const spare = others.length > 0 || children !== undefined;
  const said = text?.trim() ? text : undefined;
  const bare = images.length > 0 && said === undefined && !spare;
  const alone = images.length === 0;
  const bubble = (
    <div
      className={cx(
        styles.bub,
        tone === "user" && styles.user,
        first && styles.first,
        forks && styles.forks,
        busy && styles.busy,
        pending && alone && styles.pending,
        alone && moves,
      )}
      {...(alone ? moving : {})}
    >
      {text !== undefined ? <Markdown text={text} reserve={!spare} /> : null}
      {children}
      <Attachments specs={others} />
      {spare ? <div className={styles.row} /> : null}
      <span className={styles.meta}>
        {button}
        <EventTime ts={ts} />
        {!pending && (copy !== undefined || text !== undefined) ? <CopyButton text={copy ?? text ?? ""} /> : null}
      </span>
      {alone ? reveal : null}
    </div>
  );
  if (alone) {
    return (
      <>
        {bubble}
        {menu}
      </>
    );
  }

  const time = bare ? (
    <span className={styles.lone}>
      {button}
      <EventTime ts={ts} />
    </span>
  ) : null;
  if (tone === "user") {
    return (
      <>
        <div className={cx(styles.stack, styles.mine, pending && styles.pending, moves)} data-pictures {...moving}>
          <Pictures specs={images} place="user" caption={said} />
          {bare ? time : bubble}
          {reveal}
        </div>
        {menu}
      </>
    );
  }
  return (
    <>
      <div className={cx(styles.stack, moves)} data-pictures {...moving}>
        {bare ? null : bubble}
        <div className={styles.indent}>
          <Pictures specs={images} place="agent" caption={said} />
        </div>
        {time}
        {reveal}
      </div>
      {menu}
    </>
  );
}
