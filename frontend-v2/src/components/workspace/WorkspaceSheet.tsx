"use client";

import { splitPath } from "@waypoint/web-core/workspacePaths";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { FileName } from "@/components/ui/FileName";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { Sheet } from "@/components/ui/Dialog";
import { MenuButton, type MenuButtonItem } from "@/components/ui/MenuButton";

import { ExplorerLayout } from "./ExplorerLayout";
import styles from "./WorkspaceSheet.module.css";
import { useWorkspace } from "./WorkspaceProvider";

interface WorkspaceSheetProps {
  open: boolean;
  onClose: () => void;
}

// The phone's explorer: a full-height sheet of the tree, which a file pushes the file view over.
export function WorkspaceSheet({ open, onClose }: WorkspaceSheetProps) {
  const { explorer } = useWorkspace();
  const viewing = explorer.pane === "preview" && explorer.openPath !== null;
  const root = explorer.root?.worktreePath ?? explorer.root?.cwd ?? null;
  return (
    <Sheet
      open={open}
      onClose={onClose}
      title={viewing ? (explorer.openPath ?? "File") : "Workspace"}
      subtitle={viewing ? undefined : root ? <PathLabel dir={root} base="" full={root} className={styles.root} /> : undefined}
      header={viewing ? <FileHeader onBack={() => explorer.setPane("tree")} /> : undefined}
      hideClose={viewing}
      closeAlign="start"
      flush
      tall
    >
      <ExplorerLayout stacked previewHeader={false} />
    </Sheet>
  );
}

// The pushed file view's header: back, the name over its folder, and the actions in an overflow menu.
function FileHeader({ onBack }: { onBack: () => void }) {
  const { explorer } = useWorkspace();
  const { openPath, rawUrl, file } = explorer;
  if (!openPath) return null;
  const { dir, base } = splitPath(openPath);
  const items: MenuButtonItem[] = [
    { id: "path", label: "Copy path" },
    { id: "contents", label: "Copy contents", disabled: !file.data?.content },
    ...(rawUrl ? [{ id: "raw", label: "Open raw" }] : []),
    { id: "refresh", label: "Refresh" },
  ];
  const select = (id: string) => {
    if (id === "path") void explorer.copyPath();
    else if (id === "contents") void explorer.copyContents();
    else if (id === "raw" && rawUrl) window.open(rawUrl, "_blank", "noopener,noreferrer");
    else if (id === "refresh") explorer.refreshPreview();
  };
  return (
    <div className={styles.fileHeader}>
      <IconButton label="Back to files" size="sm" className={styles.back} onClick={onBack}>
        <Icon name="chevron-left" size={22} />
      </IconButton>
      <div className={styles.names}>
        <FileName name={base} className={styles.base} />
        {dir ? <PathLabel dir={dir} base="" full={openPath} className={styles.dir} /> : null}
      </div>
      <MenuButton label="File actions" title={base} subtitle={dir || undefined} size="sm" items={items} onSelect={select} />
    </div>
  );
}
