"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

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
// which start over with another diff or path.
export function useDiffView(diffText: string, path: string): DiffView {
  const lines = useHighlightedDiff(diffText, path);
  const rows = useMemo(() => diffRows(lines), [lines]);
  const gutter = useMemo(() => gutterWidth(rows), [rows]);
  const segments = useMemo(() => computeSegments(rows), [rows]);
  const spans = useMemo(() => foldSegments(segments), [segments]);
  const [folds, setFolds] = useState<FoldMap>({});
  useEffect(() => {
    setFolds({});
  }, [diffText, path]);
  const display = useMemo(() => buildDisplay(segments, rows, folds), [segments, rows, folds]);
  const expand = useCallback((key: string, step: FoldStep) => setFolds((prev) => expandFold(spans, prev, key, step)), [spans]);
  const expandAll = useCallback(() => setFolds(expandEveryFold(spans)), [spans]);
  const collapseAll = useCallback(() => setFolds({}), []);
  return { rows, gutter, display, hidden: hiddenLines(display), hasFolds: spans.size > 0, expand, expandAll, collapseAll };
}
