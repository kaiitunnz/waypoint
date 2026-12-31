import type { RefObject } from "react";

import { oneLine } from "@waypoint/web-core/session/fork";

import { Flyout } from "@/components/ui/Flyout";
import { Menu, MenuItem } from "@/components/ui/Popover";
import { Cut } from "@/components/ui/Reveal";

import type { MessageFork } from "./MessageFork";

interface MessageMenuProps {
  fork: MessageFork;
  sequence: number;
  text: string;
  // One of the human's messages, which can also be edited in a fork.
  own: boolean;
  open: boolean;
  onClose: () => void;
  triggerRef: RefObject<HTMLButtonElement | null>;
}

export function MessageMenu({ fork, sequence, text, own, open, onClose, triggerRef }: MessageMenuProps) {
  const choose = (run: () => void) => {
    onClose();
    run();
  };
  const busy = fork.pending !== null;
  return (
    <Flyout
      open={open}
      onClose={onClose}
      triggerRef={triggerRef}
      title={own ? "Your message" : "Message"}
      label="Message actions"
      subtitle={<Cut text={oneLine(text)} />}
      width={220}
      align="right"
      flush
    >
      <Menu label="Message actions">
        <MenuItem disabled={busy} onSelect={() => choose(() => fork.upTo(sequence))}>
          Fork up to here
        </MenuItem>
        {own && fork.startable.has(sequence) ? (
          <MenuItem disabled={busy} onSelect={() => choose(() => fork.from(sequence))}>
            Fork from here
          </MenuItem>
        ) : null}
        {own ? (
          <MenuItem disabled={busy} onSelect={() => choose(() => fork.edit(sequence, text))}>
            Edit in a fork
          </MenuItem>
        ) : null}
      </Menu>
    </Flyout>
  );
}
