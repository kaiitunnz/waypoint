// Input picks the chrome and width picks the layout. Stylesheets repeat these
// queries: the input one for chrome and density, the width one for layout.
export const POINTER_QUERY = "(hover: hover) and (pointer: fine)";
export const MULTI_COLUMN_QUERY = "(min-width: 900px)";

// From these widths the session rail and side pane open until the person decides.
export const RAIL_AUTO_QUERY = "(min-width: 1100px)";
export const PANE_AUTO_QUERY = "(min-width: 1280px)";

// A pointer session header narrower than this takes its compact controls.
export const COMPACT_HEADER_WIDTH = 580;

// How the session rail and side pane appear: beside the conversation, drawn over
// it on request, or not at all.
export type SidePanelMode = "columns" | "drawers" | "none";

export function sidePanelMode(pointer: boolean, multiColumn: boolean): SidePanelMode {
  if (multiColumn) return "columns";
  return pointer ? "drawers" : "none";
}

// A touch screen with room for one column gets the phone composition of a page;
// every other client gets the full one, reflowed to its width.
export function isPhoneLayout(pointer: boolean, multiColumn: boolean): boolean {
  return !pointer && !multiColumn;
}

// The workspace explorer's side pane: it opens wide on Files and Changes.
export const WORKSPACE_PANE_DEFAULT = 880;
// A pane narrower than this stacks the explorer's tree and preview, one at a time.
export const STACKED_PANE_WIDTH = 700;
// The conversation never gives up less than this, and prefers this much before the rail yields.
export const CONVERSATION_MIN = 330;
export const CONVERSATION_COMFORT = 496;
export const SESSION_RAIL_WIDTH = 272;
// The nav rail beside the screen, which a window's width includes and the screen's does not.
export const NAV_RAIL_WIDTH = 64;

export interface RailFoldInput {
  // The session screen's own width, nav rail excluded.
  screenWidth: number;
  railOpen: boolean;
  paneOpen: boolean;
  // The pane is showing a wide view (Files or Changes); Overview and Settings never fold the rail.
  paneWide: boolean;
  // The pane's width as laid out.
  paneWidth: number;
}

// Whether the session rail yields its column: a wide pane is open and, with the rail beside it, the
// conversation would be left less than it is comfortable with. The person's own setting for the rail
// is untouched; it returns when there is room again.
export function railFolds({ screenWidth, railOpen, paneOpen, paneWide, paneWidth }: RailFoldInput): boolean {
  if (!railOpen || !paneOpen || !paneWide) return false;
  return screenWidth - SESSION_RAIL_WIDTH - paneWidth < CONVERSATION_COMFORT;
}
