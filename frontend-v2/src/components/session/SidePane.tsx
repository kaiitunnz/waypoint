"use client";

import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { sessionFilesHref } from "@waypoint/web-core/shellNav";

import { Icon } from "@/components/ui/Icon";
import { IconLink } from "@/components/ui/IconButton";
import { StagedDot } from "@/components/ui/StagedDot";
import { ChangesTab } from "@/components/workspace/ChangesTab";
import { FilesTab } from "@/components/workspace/FilesTab";
import { PaneSeam } from "@/components/workspace/PaneWidth";
import { ShownProvider } from "@/components/workspace/Shown";
import { useWorkspace } from "@/components/workspace/WorkspaceProvider";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import { Inspector, type InspectorProps } from "./inspector/Inspector";
import { PanelButton, type PanelControl } from "./PanelButton";
import styles from "./SidePane.module.css";

export type PaneTab = "overview" | "changes" | "files" | "settings";

// Files and Changes open the pane wide, behind a seam.
export const isWidePaneTab = (tab: PaneTab) => tab === "files" || tab === "changes";

const TABS: { id: PaneTab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "settings", label: "Settings" },
  { id: "files", label: "Files" },
  { id: "changes", label: "Changes" },
];

interface SidePaneProps {
  tab: PaneTab;
  onTab: (tab: PaneTab) => void;
  // A change is applying: the tabs wait until its outcome has been seen.
  tabsLocked: boolean;
  // The settings form, once its tab has been visited. It stays mounted, hidden, while
  // another tab shows, so its draft is not lost.
  settings: ReactNode;
  // The draft holds a change not yet applied.
  settingsStaged: boolean;
  // Null until the session has loaded.
  inspector: Omit<InspectorProps, "surface"> | null;
  control: PanelControl;
  // The pane is a column of the screen, which its seam resizes; a drawer has the width it is given.
  column?: boolean;
}

// The Changes tab's count, once git has answered.
function ChangesCount() {
  const { explorer } = useWorkspace();
  return explorer.changedCount > 0 ? <span className={styles.count}>{explorer.changedCount}</span> : null;
}

// Opens the explorer on its own page, at the file the tab has open; the pane's own state stays with the session.
function FullPageLink({ tab }: { tab: PaneTab }) {
  const { explorer, sessionId, changeSelection } = useWorkspace();
  const { serverRef } = useShellData();
  const href = tab === "changes" && changeSelection ? sessionFilesHref(sessionId, serverRef, changeSelection.path) : explorer.fullPageHref;
  return (
    <IconLink label="Open in full page" size="sm" href={href}>
      <Icon name="fullscreen" size={18} />
    </IconLink>
  );
}

// The terminal is a main-pane view, never a tab here.
export function SidePane({ tab, onTab, tabsLocked, settings, settingsStaged, inspector, control, column = false }: SidePaneProps) {
  const tabs = useRef<Record<PaneTab, HTMLButtonElement | null>>({ overview: null, changes: null, files: null, settings: null });

  const onKeyDown = (event: KeyboardEvent) => {
    if (tabsLocked || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const index = TABS.findIndex((item) => item.id === tab);
    const next = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: TABS.length - 1 }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const target = TABS[(next + TABS.length) % TABS.length].id;
    onTab(target);
    tabs.current[target]?.focus();
  };
  const tablist = useRef<HTMLDivElement>(null);
  // Focus follows the form off the screen: when it unmounts under a focused button, or the pane
  // is sent to the Settings tab from elsewhere, the tab takes it.
  const showingSettings = Boolean(settings);
  const wasShowing = useRef(false);
  useEffect(() => {
    const active = document.activeElement;
    const lost = wasShowing.current && !showingSettings && (!active || active === document.body);
    wasShowing.current = showingSettings;
    if (lost) tabs.current[tab]?.focus();
  }, [showingSettings, tab]);
  useEffect(() => {
    if (tab !== "settings") return;
    const timer = window.setTimeout(() => {
      if (!tablist.current?.contains(document.activeElement)) tabs.current.settings?.focus();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [tab]);
  // Files and Changes stay mounted, hidden, once visited, so each keeps its scroll position.
  const [visited, setVisited] = useState<Record<"files" | "changes", boolean>>({ files: false, changes: false });
  if ((tab === "files" || tab === "changes") && !visited[tab]) setVisited({ ...visited, [tab]: true });
  const wide = isWidePaneTab(tab);
  const { openTarget } = useWorkspace().explorer;
  // Held so the Changes tab, which takes it, is not re-rendered with every render of the pane.
  const onTabRef = useRef(onTab);
  useEffect(() => {
    onTabRef.current = onTab;
  });
  const showInFiles = useCallback(
    (path: string) => {
      openTarget({ kind: "file", path });
      onTabRef.current("files");
    },
    [openTarget],
  );
  const trailing = (
    <span className={styles.trailing}>
      {wide ? <FullPageLink tab={tab} /> : null}
      <PanelButton panel="pane" control={control} disabled={tabsLocked} />
    </span>
  );
  return (
    <aside className={styles.pane} aria-label="Session details" data-side-pane="">
      {wide && column ? <PaneSeam /> : null}
      <div className={styles.top}>
        <div ref={tablist} role="tablist" aria-label="Pane tabs" className={styles.tabs} onKeyDown={onKeyDown}>
          {TABS.map((item) => (
            <button
              key={item.id}
              ref={(node) => {
                tabs.current[item.id] = node;
              }}
              type="button"
              role="tab"
              id={`pane-tab-${item.id}`}
              aria-selected={item.id === tab}
              aria-controls={item.id === tab ? "pane-panel" : undefined}
              tabIndex={item.id === tab ? 0 : -1}
              disabled={tabsLocked && item.id !== tab}
              className={cx(styles.tab, item.id === tab && styles.on)}
              onClick={() => onTab(item.id)}
            >
              {item.label}
              {item.id === "settings" && settingsStaged ? <StagedDot /> : null}
              {item.id === "changes" ? <ChangesCount /> : null}
            </button>
          ))}
        </div>
        {trailing}
      </div>
      <div
        role="tabpanel"
        id="pane-panel"
        tabIndex={-1}
        aria-labelledby={`pane-tab-${tab}`}
        className={cx(styles.body, wide && styles.wide)}
      >
        {tab === "overview" ? (
          inspector ? (
            <Inspector surface="pane" {...inspector} />
          ) : null
        ) : null}
        {visited.files ? (
          <div className={styles.kept} data-active={tab === "files" ? "" : undefined} inert={tab !== "files"}>
            <ShownProvider value={tab === "files"}>
              <FilesTab />
            </ShownProvider>
          </div>
        ) : null}
        {visited.changes ? (
          <div className={styles.kept} data-active={tab === "changes" ? "" : undefined} inert={tab !== "changes"}>
            <ShownProvider value={tab === "changes"}>
              <ChangesTab onShowInFiles={showInFiles} />
            </ShownProvider>
          </div>
        ) : null}
        {settings ? (
          <div className={styles.settings} hidden={tab !== "settings"}>
            {settings}
          </div>
        ) : null}
      </div>
    </aside>
  );
}
