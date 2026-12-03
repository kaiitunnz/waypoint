"use client";

import { useCallback, useMemo, useState } from "react";

import {
  buildDisplay,
  computeSegments,
  diffRows,
  expandEveryFold,
  expandFold,
  foldSegments,
  gutterWidth,
  hiddenLines,
  type DisplayItem,
  type FoldMap,
  type FoldStep,
} from "../workspace/diffView";
import type { DiffLine } from "../highlight";
import { useHighlightedDiff } from "./useHighlighted";

const NO_FOLDS: FoldMap = {};

export interface DiffView {
  rows: DiffLine[];
  // The line-number gutter's width, in characters.
  gutter: string;
  display: DisplayItem[];
  // Lines still folded away, and whether the diff folds anything at all.
  hidden: number;
  hasFolds: boolean;
  expand: (key: string, step: FoldStep) => void;
  expandAll: () => void;
  collapseAll: () => void;
}

// A unified diff ready to draw: highlighted rows, their folds and the reader's openings of them,
// which start over with another diff text or path.
export function useDiffView(diffText: string, path: string): DiffView {
  const lines = useHighlightedDiff(diffText, path);
  const rows = useMemo(() => diffRows(lines), [lines]);
  const gutter = useMemo(() => gutterWidth(rows), [rows]);
  const segments = useMemo(() => computeSegments(rows), [rows]);
  const spans = useMemo(() => foldSegments(segments), [segments]);
  // The openings belong to the diff they were made in: another text or path starts over, in the same render.
  const [opened, setOpened] = useState({ text: diffText, path, folds: NO_FOLDS });
  if (opened.text !== diffText || opened.path !== path) setOpened({ text: diffText, path, folds: NO_FOLDS });
  const { folds } = opened;
  const display = useMemo(() => buildDisplay(segments, rows, folds), [segments, rows, folds]);
  const expand = useCallback((key: string, step: FoldStep) => setOpened((prev) => ({ ...prev, folds: expandFold(spans, prev.folds, key, step) })), [spans]);
  const expandAll = useCallback(() => setOpened((prev) => ({ ...prev, folds: expandEveryFold(spans) })), [spans]);
  const collapseAll = useCallback(() => setOpened((prev) => ({ ...prev, folds: NO_FOLDS })), []);
  return { rows, gutter, display, hidden: hiddenLines(display), hasFolds: spans.size > 0, expand, expandAll, collapseAll };
}
