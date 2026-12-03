import type { ReactNode } from "react";

import { splitPath } from "@waypoint/web-core/workspacePaths";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";

import styles from "./ExplorerHeader.module.css";

interface ExplorerHeaderProps {
  path: string;
  // Where the explorer stacks, the way back to the list or tree.
  back?: { label: string; onClick: () => void };
  // The actions on the file, at the right.
  children: ReactNode;
}

export function ExplorerHeader({ path, back, children }: ExplorerHeaderProps) {
  return (
    <div className={styles.header}>
      {back ? (
        <IconButton label={back.label} size="sm" className={styles.back} onClick={back.onClick}>
          <Icon name="chevron-left" size={20} />
        </IconButton>
      ) : null}
      <div className={styles.path}>
        <PathLabel {...splitPath(path)} full={path} />
      </div>
      <div className={styles.actions}>{children}</div>
    </div>
  );
}
