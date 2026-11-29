import type { InspectorActionId, InspectorActions } from "@waypoint/web-core/session/inspectorActions";

import { Button } from "@/components/ui/Button";
import { Icon, type IconName } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import styles from "./Actions.module.css";

const ICON: Record<InspectorActionId, IconName> = {
  switch: "switch",
  terminal: "terminal",
  chat: "chat",
  files: "files",
  settings: "settings",
  rename: "pencil",
  pin: "pin",
  unpin: "pin",
  refresh: "refresh",
  reconnect: "reset",
  terminate: "power",
  delete: "trash",
};

interface ActionsProps {
  actions: InspectorActions;
  onAction: (id: InspectorActionId) => void;
}

export function ActionTiles({ actions, onAction }: ActionsProps) {
  return (
    <div className={styles.tiles} role="group" aria-label="Actions">
      {actions.main.map((action) => (
        <button key={action.id} type="button" className={cx(styles.tile, action.danger && styles.danger)} onClick={() => onAction(action.id)}>
          <span className={styles.icon}>
            <Icon name={ICON[action.id]} size={21} strokeWidth={1.7} />
          </span>
          {action.label}
        </button>
      ))}
    </div>
  );
}

export function ActionsFoot({ foot, onAction }: { foot: NonNullable<InspectorActions["foot"]>; onAction: ActionsProps["onAction"] }) {
  return (
    <div className={styles.foot}>
      {foot.reconnect ? (
        <Button variant="text" size="sm" onClick={() => onAction("reconnect")}>
          {foot.reconnect.label}
        </Button>
      ) : null}
      <Button variant="danger" className={styles.end} onClick={() => onAction(foot.end.id)}>
        {foot.end.label}
      </Button>
    </div>
  );
}
