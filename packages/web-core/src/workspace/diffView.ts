import type { EventDiffPreviewFile } from "../events";
import type { DiffLine } from "../highlight";
import { lineNumberWidth } from "./preview";

// Below this container width the side-by-side layout is too cramped, so a diff opens inline until
// the reader picks Split.
export const SPLIT_MIN_WIDTH = 720;
// Below this width a diff is Inline only: there is no Split to choose.
export const SPLIT_CHOICE_MIN_WIDTH = 520;
// Unchanged lines kept next to each change.
const CONTEXT = 3;
// The fewest hidden unchanged lines worth a fold.
const MIN_FOLD = 4;
// Lines one step reveals from a fold.
export const EXPAND_STEP = 20;

export type DiffLayout = "inline" | "split";

export type Segment = { type: "row"; index: number } | { type: "fold"; key: string; start: number; end: number };
export type FoldSegment = Extract<Segment, { type: "fold" }>;

// The part of a fold still hidden, as indexes into the rows: [from, to).
export interface FoldBounds {
  from: number;
  to: number;
}
export type FoldMap = Record<string, FoldBounds>;

export type DisplayItem =
  | { type: "line"; row: DiffLine }
  | { type: "fold"; key: string; count: number; isTop: boolean; isBottom: boolean };

export type FoldItem = Extract<DisplayItem, { type: "fold" }>;

export interface SplitPair {
  left: DiffLine | null;
  right: DiffLine | null;
}

export type SplitItem = { type: "pair"; key: string; pair: SplitPair } | { type: "fold"; item: FoldItem };

export type FoldStep = "up" | "down" | "all";

// Only file lines are drawn; the file and hunk headers go, so the view reads as the whole file with
// its changes marked. (The server sends one hunk spanning the whole file.)
export function diffRows(lines: readonly DiffLine[]): DiffLine[] {
  return lines.filter((line) => line.kind !== "meta" && line.kind !== "hunk");
}

// The width of a line-number gutter: the digits of the largest number in the diff, in characters.
export function gutterWidth(rows: readonly DiffLine[]): string {
  let max = 1;
  for (const row of rows) {
    if (row.oldNo && row.oldNo > max) max = row.oldNo;
    if (row.newNo && row.newNo > max) max = row.newNo;
  }
  return lineNumberWidth(max);
}

// Keep CONTEXT unchanged lines around every change and mark the longer runs of untouched context,
// the head and tail of the file included, as folds.
export function computeSegments(rows: readonly DiffLine[]): Segment[] {
  const near = rows.map(() => false);
  rows.forEach((row, i) => {
    if (row.kind === "context") return;
    for (let j = Math.max(0, i - CONTEXT); j <= Math.min(rows.length - 1, i + CONTEXT); j += 1) near[j] = true;
  });
  const segments: Segment[] = [];
  let i = 0;
  while (i < rows.length) {
    if (near[i] || rows[i].kind !== "context") {
      segments.push({ type: "row", index: i });
      i += 1;
      continue;
    }
    let j = i;
    while (j < rows.length && !near[j] && rows[j].kind === "context") j += 1;
    if (j - i >= MIN_FOLD) {
      segments.push({ type: "fold", key: `fold-${i}`, start: i, end: j });
    } else {
      for (let k = i; k < j; k += 1) segments.push({ type: "row", index: k });
    }
    i = j;
  }
  return segments;
}

export function foldSegments(segments: readonly Segment[]): Map<string, FoldSegment> {
  const map = new Map<string, FoldSegment>();
  for (const segment of segments) if (segment.type === "fold") map.set(segment.key, segment);
  return map;
}

// What of a fold's run is still hidden, kept inside the run: openings made in another diff may name
// lines this one does not have.
function boundsOf(span: FoldSegment, folds: FoldMap): FoldBounds {
  const held = folds[span.key];
  if (!held) return { from: span.start, to: span.end };
  const from = Math.min(Math.max(held.from, span.start), span.end);
  return { from, to: Math.min(Math.max(held.to, from), span.end) };
}

// The rows and folds as shown: each fold holds back only what is still hidden of its run.
export function buildDisplay(segments: readonly Segment[], rows: readonly DiffLine[], folds: FoldMap): DisplayItem[] {
  const out: DisplayItem[] = [];
  for (const segment of segments) {
    if (segment.type === "row") {
      out.push({ type: "line", row: rows[segment.index] });
      continue;
    }
    const bounds = boundsOf(segment, folds);
    for (let k = segment.start; k < bounds.from; k += 1) out.push({ type: "line", row: rows[k] });
    if (bounds.from < bounds.to) {
      out.push({
        type: "fold",
        key: segment.key,
        count: bounds.to - bounds.from,
        isTop: segment.start === 0,
        isBottom: segment.end === rows.length,
      });
    }
    for (let k = bounds.to; k < segment.end; k += 1) out.push({ type: "line", row: rows[k] });
  }
  return out;
}

// One step of a fold: "down" shows the next lines below the content above it, "up" the lines just
// above the content below it, "all" the whole run.
export function expandFold(spans: ReadonlyMap<string, FoldSegment>, folds: FoldMap, key: string, step: FoldStep): FoldMap {
  const span = spans.get(key);
  if (!span) return folds;
  const b = boundsOf(span, folds);
  const next: FoldBounds =
    step === "down"
      ? { from: Math.min(b.to, b.from + EXPAND_STEP), to: b.to }
      : step === "up"
        ? { from: b.from, to: Math.max(b.from, b.to - EXPAND_STEP) }
        : { from: b.to, to: b.to };
  return { ...folds, [key]: next };
}

// Every fold fully open.
export function expandEveryFold(spans: ReadonlyMap<string, FoldSegment>): FoldMap {
  const folds: FoldMap = {};
  for (const [key, span] of spans) folds[key] = { from: span.end, to: span.end };
  return folds;
}

// How many lines the diff still folds away.
export function hiddenLines(display: readonly DisplayItem[]): number {
  return display.reduce((sum, item) => sum + (item.type === "fold" ? item.count : 0), 0);
}

// Pair deletions with the additions that replace them so a change block lines up side by side;
// context lines mirror on both sides.
export function buildSplitPairs(rows: readonly DiffLine[]): SplitPair[] {
  const pairs: SplitPair[] = [];
  let index = 0;
  while (index < rows.length) {
    if (rows[index].kind === "context") {
      pairs.push({ left: rows[index], right: rows[index] });
      index += 1;
      continue;
    }
    const dels: DiffLine[] = [];
    const adds: DiffLine[] = [];
    while (index < rows.length && rows[index].kind === "del") dels.push(rows[index++]);
    while (index < rows.length && rows[index].kind === "add") adds.push(rows[index++]);
    const span = Math.max(dels.length, adds.length);
    for (let k = 0; k < span; k += 1) pairs.push({ left: dels[k] ?? null, right: adds[k] ?? null });
  }
  return pairs;
}

// The display as split rows: the lines between two folds are paired within their own run.
export function buildSplitDisplay(display: readonly DisplayItem[]): SplitItem[] {
  const out: SplitItem[] = [];
  let run: DiffLine[] = [];
  let runStart = 0;
  const flush = () => {
    buildSplitPairs(run).forEach((pair, i) => out.push({ type: "pair", key: `s${runStart}-${i}`, pair }));
    run = [];
  };
  display.forEach((item, index) => {
    if (item.type === "line") {
      if (!run.length) runStart = index;
      run.push(item.row);
    } else {
      flush();
      out.push({ type: "fold", item });
    }
  });
  flush();
  return out;
}

// Why a file has nothing to draw, or null where it has rows. `binaryNote` is what a binary file says.
export function diffEmptyReason(file: EventDiffPreviewFile | undefined, rows: readonly DiffLine[], binaryNote = "Binary file — open the Content tab."): string | null {
  if (!file) return "No changes against HEAD";
  if (file.unavailableReason || (!file.diff && !rows.length)) {
    return file.binary ? binaryNote : (file.unavailableReason ?? "No diff content available.");
  }
  return null;
}

export type DiffRoom = "narrow" | "roomy" | "wide";

// How much room a diff's container has: too little to choose a layout, enough to choose, and enough
// that Split is the default.
export function diffRoom(width: number): DiffRoom {
  return width >= SPLIT_MIN_WIDTH ? "wide" : width >= SPLIT_CHOICE_MIN_WIDTH ? "roomy" : "narrow";
}

// The layout in use: Inline where the container is too narrow to choose, else the reader's choice, else
// Split where the container has the room.
export function chooseLayout(override: DiffLayout | null, room: DiffRoom): DiffLayout {
  if (room === "narrow") return "inline";
  return override ?? (room === "wide" ? "split" : "inline");
}
