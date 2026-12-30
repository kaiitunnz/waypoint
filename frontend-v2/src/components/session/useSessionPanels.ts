"use client";

import { useEffect, useState } from "react";

import { PANE_AUTO_QUERY, RAIL_AUTO_QUERY, sidePanelMode } from "@waypoint/web-core/layoutRules";

import { useMultiColumn, usePointerUI } from "@/lib/layout";
import { usePanelOpen } from "@/lib/local-setting";

import { focusPanelToggle, type PanelControl, type SidePanel } from "./PanelButton";

// The toggle to focus on the next session screen: a session picked in a drawer
// replaces the screen the drawer was opened from.
let refocus: SidePanel | null = null;

// The session rail and side pane. As columns they stay as the person left them;
// as drawers they are open only until closed. A wide pane can fold the rail's column away
// (`railFolded`): the rail is then a drawer, opened by its toggle, and the person's own choice for
// the column is kept for when there is room again.
export function useSessionPanels(railFolded = false, hasRail = true) {
  const pointer = usePointerUI();
  const multiColumn = useMultiColumn();
  const mode = sidePanelMode(pointer, multiColumn);
  const railColumn = usePanelOpen("waypoint-session-rail", RAIL_AUTO_QUERY);
  const paneColumn = usePanelOpen("waypoint-session-pane", PANE_AUTO_QUERY);
  const [drawer, setDrawer] = useState<SidePanel | null>(null);
  const foldedRail = mode === "columns" && railFolded;
  const railChosen = hasRail && railColumn[0];
  // A window widened past the drawers must not bring one back when narrowed again; a folded rail's
  // drawer ends with the fold.
  if (drawer !== null && mode !== "drawers" && !(foldedRail && drawer === "rail")) setDrawer(null);

  useEffect(() => {
    if (refocus === null) return;
    focusPanelToggle(refocus);
    refocus = null;
  }, []);

  const control = (panel: SidePanel, [columnOpen, setColumnOpen]: ReturnType<typeof usePanelOpen>): PanelControl =>
    mode === "columns" && !(foldedRail && panel === "rail")
      ? { open: columnOpen, inColumn: columnOpen, toggle: () => setColumnOpen(!columnOpen), show: () => setColumnOpen(true) }
      : { open: drawer === panel, inColumn: false, toggle: () => setDrawer(drawer === panel ? null : panel), show: () => setDrawer(panel) };

  return {
    mode,
    rail: control("rail", [railChosen, railColumn[1]]),
    // Whether the rail's column is open by the person's choice, folded away or not.
    railColumnOpen: railChosen,
    pane: control("pane", paneColumn),
    drawer,
    closeDrawer: () => setDrawer(null),
    pickFromDrawer: (anotherSession: boolean) => {
      if (anotherSession) refocus = drawer;
      setDrawer(null);
    },
  };
}
