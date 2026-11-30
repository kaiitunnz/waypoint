import { isTextEntry } from "./keyboardInset";

const MARGIN = 8;

const REGION = "[data-reveal-region]";

// Marks a block that owns a field and the actions that act on it (Save, Send, Connect): the reveal keeps
// the whole block in view, not only the field.
export const revealRegionProps = { "data-reveal-region": "" } as const;

interface Band {
  top: number;
  bottom: number;
}

// How far to scroll so `region` (the field's block, or the field) lies inside `view`, both in the same
// coordinates: positive is down. The field stays in view: a region taller than the view lines up the
// field's top edge instead.
export function scrollDelta(field: Band, view: Band, region: Band = field): number {
  if (region.bottom + MARGIN > view.bottom) return Math.min(region.bottom + MARGIN - view.bottom, field.top - view.top);
  if (field.top - MARGIN < view.top) return field.top - MARGIN - view.top;
  return 0;
}

// Scrolls each scroller above the focused field so the field, with its block (`revealRegionProps`), lies
// in the part the keyboard leaves free, and the document only for a field in its flow, not under a fixed
// ancestor. xterm's hidden helper textarea follows the terminal cursor and is skipped.
export function revealFocusedField(doc: Document, win: Window): void {
  const field = doc.activeElement;
  if (!(field instanceof HTMLElement) || !isTextEntry(field) || field.closest(".xterm")) return;
  const region = field.closest(REGION) ?? field;
  const viewport = win.visualViewport;
  const top = viewport?.offsetTop ?? 0;
  const visible = { top, bottom: top + (viewport?.height ?? win.innerHeight) };

  for (let node = field.parentElement; node && node !== doc.documentElement; node = node.parentElement) {
    const style = win.getComputedStyle(node);
    const scrolls = (style.overflowY === "auto" || style.overflowY === "scroll") && node.scrollHeight > node.clientHeight;
    if (scrolls) {
      const box = node.getBoundingClientRect();
      const dy = scrollDelta(field.getBoundingClientRect(), { top: Math.max(box.top, visible.top), bottom: Math.min(box.bottom, visible.bottom) }, region.getBoundingClientRect());
      if (dy !== 0) node.scrollTop += dy;
    }
    if (style.position === "fixed") return;
  }
  const root = doc.scrollingElement;
  if (root && root.scrollHeight > root.clientHeight) {
    const dy = scrollDelta(field.getBoundingClientRect(), visible, region.getBoundingClientRect());
    if (dy !== 0) win.scrollBy(0, dy);
  }
}
