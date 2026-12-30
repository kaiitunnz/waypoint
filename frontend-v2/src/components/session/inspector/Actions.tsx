import type { InspectorAction, InspectorActionId, InspectorFoot } from "@waypoint/web-core/session/inspectorActions";

import { Button } from "@/components/ui/Button";
import { Icon, type IconName } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import styles from "./Actions.module.css";

const ICON: Record<InspectorActionId, IconName> = {
  switch: "switch",
  new: "plus",
  terminal: "terminal",
  chat: "chat",
  files: "files",
  workspace: "workspace",
  settings: "settings",
  rename: "pencil",
  pin: "pin",
  unpin: "pin",
  refresh: "refresh",
  reconnect: "reset",
  clear: "eraser",
  terminate: "power",
  delete: "trash",
};

type OnAction = (id: InspectorActionId) => void;

export function ActionTiles({ tiles, onAction }: { tiles: InspectorAction[]; onAction: OnAction }) {
  return (
    <div className={styles.tiles} role="group" aria-label="Actions">
      {tiles.map((action) => (
        <button key={action.id} type="button" className={cx(styles.tile, action.tone === "danger" && styles.danger)} onClick={() => onAction(action.id)}>
          <span className={styles.icon}>
            <Icon name={ICON[action.id]} size={21} strokeWidth={1.7} />
          </span>
          {action.label}
        </button>
      ))}
    </div>
  );
}

export function ActionsFoot({ foot: { reconnect, clear, end }, onAction }: { foot: InspectorFoot; onAction: OnAction }) {
  return (
    <div className={styles.foot}>
      {[reconnect, clear].map((action) =>
        action ? (
          // Where nothing ends the session, the last of these takes the end's place.
          <Button key={action.id} variant="text" size="sm" className={end === null && action === clear ? styles.end : undefined} onClick={() => onAction(action.id)}>
            {action.label}
          </Button>
        ) : null,
      )}
      {end ? (
        <Button variant="danger" className={styles.end} onClick={() => onAction(end.id)}>
          {end.label}
        </Button>
      ) : null}
    </div>
  );
}
