"use client";

import { useRef, useState } from "react";

import { splitImages } from "@waypoint/web-core/attachments";
import type { AttachmentSpec } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { Menu, MenuItem, Popover } from "@/components/ui/Popover";
import { cx } from "@/lib/cx";

import { Attachments } from "./Attachments";
import bubble from "./Bubble.module.css";
import { Markdown } from "./Markdown";
import { Pictures } from "./Pictures";
import { ShellBlock } from "./ShellCard";
import styles from "./UnsentMessage.module.css";

// The height the menu needs below the sign before it opens upwards instead.
const MENU_ROOM = 190;

export interface UnsentActions {
  // Both left out where the screen has nothing to send with.
  retry?: () => void;
  edit?: () => void;
  // Whether the box takes this text now, asked as the menu opens.
  canEdit: () => boolean;
  remove: () => void;
}

// The sign beside what did not go out, and what can be done with it.
function useUnsentMenu(name: string, { retry, edit, canEdit, remove }: UnsentActions) {
  const sign = useRef<HTMLButtonElement>(null);
  const [menu, setMenu] = useState<{ side: "top" | "bottom"; editable: boolean } | null>(null);
  const toggle = () => {
    const below = window.innerHeight - (sign.current?.getBoundingClientRect().bottom ?? 0);
    setMenu(menu ? null : { side: below < MENU_ROOM ? "top" : "bottom", editable: canEdit() });
  };
  const choose = (run: () => void) => {
    setMenu(null);
    run();
  };
  const opens = { type: "button", "aria-haspopup": "dialog", "aria-expanded": menu !== null, onClick: toggle } as const;
  return {
    opens,
    sign: (
      <button {...opens} ref={sign} className={styles.sign} aria-label={`${name} actions`}>
        <Icon name="failed" size={18} strokeWidth={2} />
      </button>
    ),
    popover: (
      <Popover
        open={menu !== null}
        onOpenChange={(open) => {
          if (!open) setMenu(null);
        }}
        triggerRef={sign}
        label={`${name} actions`}
        width={180}
        align="left"
        side={menu?.side ?? "bottom"}
      >
        <Menu label={`${name} actions`}>
          {retry ? <MenuItem onSelect={() => choose(retry)}>Try again</MenuItem> : null}
          {edit ? (
            <MenuItem disabled={!menu?.editable} onSelect={() => choose(edit)}>
              Edit
            </MenuItem>
          ) : null}
          <MenuItem tone="danger" onSelect={() => choose(remove)}>
            Delete
          </MenuItem>
        </Menu>
      </Popover>
    ),
  };
}

// A message that did not go out. It stays where it was sent from, and its sign and stamp open
// what can be done with it.
export function UnsentMessage({ text, attachments = [], actions }: { text: string; attachments?: AttachmentSpec[]; actions: UnsentActions }) {
  const { opens, sign, popover } = useUnsentMenu("Not sent. Message", actions);
  const { images, others } = splitImages(attachments);
  const said = text.trim() ? text : undefined;
  return (
    <div className={styles.unsent} data-pictures={images.length ? "" : undefined}>
      {images.length ? (
        <div className={styles.pictures}>
          <Pictures specs={images} place="user" caption={said} />
        </div>
      ) : null}
      <div className={styles.line}>
        {sign}
        <div className={cx(bubble.bub, bubble.user, styles.bubble)}>
          <div className={styles.said}>
            {said ? <Markdown text={said} reserve={!others.length} /> : null}
            <Attachments specs={others} />
          </div>
          {others.length || !said ? <div className={bubble.row} /> : null}
          <span className={bubble.meta}>
            <button {...opens} className={styles.stamp}>
              Not sent
            </button>
          </span>
        </div>
      </div>
      {popover}
    </div>
  );
}

// A `!` command that did not go out, on its own block.
export function UnsentCommand({ command, actions }: { command: string; actions: UnsentActions }) {
  const { opens, sign, popover } = useUnsentMenu("Not run. Command", actions);
  return (
    <div className={cx(styles.line, styles.command)}>
      {sign}
      <ShellBlock
        command={command}
        className={styles.block}
        status={
          <button {...opens} className={cx(styles.stamp, styles.state)}>
            Not run
          </button>
        }
      />
      {popover}
    </div>
  );
}
