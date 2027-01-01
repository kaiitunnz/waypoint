import type { UnsentMessage as Unsent } from "@waypoint/web-core/session/unsentStore";

import { cx } from "@/lib/cx";

import { UnsentCommand, UnsentMessage } from "./cards/UnsentMessage";
import styles from "./TurnView.module.css";

// The messages that did not go out, and what can be done with them.
export interface TranscriptUnsent {
  messages: readonly Unsent[];
  // Both left out where the screen has nothing to send with.
  retry?: (message: Unsent) => void;
  edit?: (message: Unsent) => void;
  canEdit: (message: Unsent) => boolean;
  remove: (message: Unsent) => void;
}

export function UnsentTurn({ messages, unsent }: { messages: Unsent[]; unsent: TranscriptUnsent }) {
  const { retry, edit, canEdit, remove } = unsent;
  return (
    <div role="group" aria-label="You, not sent" data-side="user" className={cx(styles.group, styles.user)}>
      {messages.map((message) => {
        const actions = {
          retry: retry && (() => retry(message)),
          edit: edit && (() => edit(message)),
          canEdit: () => canEdit(message),
          remove: () => remove(message),
        };
        return message.shell ? (
          <UnsentCommand key={message.id} command={message.text} actions={actions} />
        ) : (
          <UnsentMessage key={message.id} text={message.text} attachments={message.attachments} actions={actions} />
        );
      })}
    </div>
  );
}
