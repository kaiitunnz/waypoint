"use client";

import { useEffect, useRef, type KeyboardEvent, type ReactNode } from "react";

import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { StagedDot } from "@/components/ui/StagedDot";
import { cx } from "@/lib/cx";

import { Inspector, type InspectorProps } from "./inspector/Inspector";
import styles from "./SidePane.module.css";

export type PaneTab = "overview" | "changes" | "files" | "settings";

const TABS: { id: PaneTab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "settings", label: "Settings" },
  { id: "changes", label: "Changes" },
  { id: "files", label: "Files" },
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
  // Closes the pane the way its toggle does, waiting while a change applies.
  onClose: () => void;
}

// The terminal is a main-pane view, never a tab here.
export function SidePane({ tab, onTab, tabsLocked, settings, settingsStaged, inspector, onClose }: SidePaneProps) {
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
  const close = (
    <span className={styles.close}>
      <IconButton label="Close side pane" size="sm" disabled={tabsLocked} onClick={onClose}>
        <Icon name="close" size={18} />
      </IconButton>
    </span>
  );
  return (
    <aside className={styles.pane} aria-label="Session details">
      <div className={styles.top}>
        <div ref={tablist} role="tablist" aria-label="Side pane" className={styles.tabs} onKeyDown={onKeyDown}>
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
            </button>
          ))}
        </div>
        {close}
      </div>
      <div
        role="tabpanel"
        id="pane-panel"
        tabIndex={tab === "overview" || tab === "settings" ? -1 : 0}
        aria-labelledby={`pane-tab-${tab}`}
        className={styles.body}
      >
        {tab === "overview" ? (
          inspector ? (
            <Inspector surface="pane" {...inspector} />
          ) : null
        ) : tab === "settings" ? null : (
          <EmptyState title="Not built yet" detail={TABS.find((item) => item.id === tab)?.label} />
        )}
        {settings ? (
          <div className={styles.settings} hidden={tab !== "settings"}>
            {settings}
          </div>
        ) : null}
      </div>
    </aside>
  );
}
