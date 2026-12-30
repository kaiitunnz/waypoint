import type { RefObject } from "react";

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
  return (
    <Flyout
      open={open}
      onClose={onClose}
      triggerRef={triggerRef}
      title={own ? "Your message" : "Message"}
      label="Message actions"
      subtitle={<Cut text={text.replace(/[`\s]+/g, " ")} />}
      width={220}
      align="right"
      flush
    >
      <Menu label="Message actions">
        <MenuItem onSelect={() => choose(() => fork.upTo(sequence))}>Fork up to here</MenuItem>
        {own && fork.startable.has(sequence) ? <MenuItem onSelect={() => choose(() => fork.from(sequence))}>Fork from here</MenuItem> : null}
        {own ? <MenuItem onSelect={() => choose(() => fork.edit(sequence, text))}>Edit in a fork</MenuItem> : null}
      </Menu>
    </Flyout>
  );
}
