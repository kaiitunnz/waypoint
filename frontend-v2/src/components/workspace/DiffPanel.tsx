"use client";

import { useCallback, type CSSProperties, type ReactNode } from "react";

import type { EventDiffPreviewFile } from "@waypoint/web-core/events";
import type { WorkspaceDiffState } from "@waypoint/web-core/hooks/useWorkspaceDiff";
import { useDiffView } from "@waypoint/web-core/hooks/useDiffView";
import { useElementWide } from "@waypoint/web-core/hooks/useElementWide";
import { chooseLayout, diffEmptyReason, EXPAND_STEP, SPLIT_MIN_WIDTH, buildSplitDisplay, type DiffLayout, type FoldItem, type FoldStep } from "@waypoint/web-core/workspace/diffView";
import type { DiffLine } from "@waypoint/web-core/highlight";

import highlight from "@/components/session/cards/Highlight.module.css";
import { DiffStat } from "@/components/session/cards/DiffStat";
import { Tokens } from "@/components/session/cards/Tokens";
import { ActionChip } from "@/components/ui/ActionChip";
import { Icon } from "@/components/ui/Icon";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { cx } from "@/lib/cx";

import styles from "./DiffPanel.module.css";
import { Toolbar } from "./Toolbar";

// Narrower than this, a diff is inline only.
const SPLIT_CHOICE_MIN_WIDTH = 520;

interface DiffPanelProps {
  state: WorkspaceDiffState;
  path: string;
  // The Content | Diff toggle of a changed file, or whatever else leads the toolbar.
  lead: ReactNode;
  // The file's size and when it was edited, after the ±counts.
  facts?: ReactNode;
  layout: DiffLayout | null;
  onLayout: (layout: DiffLayout) => void;
}

// A file's git diff: ±counts, Inline or Split, and folded context the reader opens in place.
export function DiffPanel({ state, path, lead, facts, layout, onLayout }: DiffPanelProps) {
  const file = state.data?.files[0];
  if (state.loading) return <Placeholder lead={lead}>Loading…</Placeholder>;
  if (state.error) return <Placeholder lead={lead} error>{state.error}</Placeholder>;
  if (!file) return <Placeholder lead={lead}>No changes against HEAD</Placeholder>;
  return <DiffContent key={path} file={file} path={path} lead={lead} facts={facts} layout={layout} onLayout={onLayout} />;
}

function Placeholder({ lead, error, children }: { lead: ReactNode; error?: boolean; children: ReactNode }) {
  return (
    <>
      {lead ? <Toolbar>{lead}</Toolbar> : null}
      <p className={cx(styles.note, error && styles.error)}>{children}</p>
    </>
  );
}

interface DiffContentProps {
  file: EventDiffPreviewFile;
  path: string;
  lead: ReactNode;
  facts?: ReactNode;
  layout: DiffLayout | null;
  onLayout: (layout: DiffLayout) => void;
}

function DiffContent({ file, path, lead, facts, layout: chosen, onLayout }: DiffContentProps) {
  const view = useDiffView(file.diff, path);
  const [measureWide, wide] = useElementWide<HTMLDivElement>(SPLIT_MIN_WIDTH);
  const [measureRoomy, roomy] = useElementWide<HTMLDivElement>(SPLIT_CHOICE_MIN_WIDTH);
  const measure = useCallback(
    (node: HTMLDivElement | null) => {
      measureWide(node);
      measureRoomy(node);
    },
    [measureWide, measureRoomy],
  );
  // A column too narrow for two sides has no Split to choose.
  const layout = roomy ? chooseLayout(chosen, wide) : "inline";
  const empty = diffEmptyReason(file, view.rows, "Binary file");
  const style = { "--lnw": view.gutter } as CSSProperties;
  const onFold = (key: string, step: FoldStep) => view.expand(key, step);

  return (
    <div className={styles.panel} ref={measure}>
      <Toolbar
        end={
          <>
            {view.hasFolds ? (
              <ActionChip icon={view.hidden > 0 ? "expand-all" : "fold"} onClick={view.hidden > 0 ? view.expandAll : view.collapseAll}>
                {view.hidden > 0 ? "Expand all" : "Fold"}
              </ActionChip>
            ) : null}
            {empty || !roomy ? null : (
              <SegmentedControl
                label="Diff layout"
                size="sm"
                value={layout}
                onChange={onLayout}
                segments={[
                  { value: "inline", label: "Inline" },
                  { value: "split", label: "Split" },
                ]}
              />
            )}
          </>
        }
      >
        {lead}
        <span className={styles.stat}>
          <DiffStat additions={file.additions} deletions={file.deletions} />
        </span>
        {file.truncated ? <span>truncated</span> : null}
        {facts}
      </Toolbar>
      {empty ? (
        <p className={styles.note}>{empty}</p>
      ) : (
        <div className={styles.scroll}>
          {layout === "split" ? (
            <SplitRows display={view.display} style={style} onFold={onFold} path={path} />
          ) : (
            <InlineRows display={view.display} style={style} onFold={onFold} path={path} />
          )}
        </div>
      )}
    </div>
  );
}

type Display = ReturnType<typeof useDiffView>["display"];

interface RowsProps {
  display: Display;
  style: CSSProperties;
  onFold: (key: string, step: FoldStep) => void;
  path: string;
}

function InlineRows({ display, style, onFold, path }: RowsProps) {
  return (
    <div className={cx(styles.inline, highlight.hl)} style={style} role="group" aria-label={`Diff of ${path}`}>
      {display.map((item, index) =>
        item.type === "fold" ? (
          <FoldRow key={`f${item.key}`} item={item} onFold={onFold} />
        ) : (
          <div key={index} className={cx(styles.row, styles[item.row.kind])}>
            <span className={styles.no}>{item.row.oldNo ?? ""}</span>
            <span className={styles.no}>{item.row.newNo ?? ""}</span>
            <span className={styles.sign} aria-hidden="true">
              {item.row.kind === "add" ? "+" : item.row.kind === "del" ? "−" : ""}
            </span>
            <span className={styles.code}>{item.row.tokens.length ? <Tokens tokens={item.row.tokens} /> : " "}</span>
          </div>
        ),
      )}
    </div>
  );
}

function Half({ line, side }: { line: DiffLine | null; side: "old" | "new" }) {
  const kind = line ? line.kind : "blank";
  const number = side === "old" ? line?.oldNo : line?.newNo;
  return (
    <>
      <span className={cx(styles.no, styles.cell, styles[kind])}>{number ?? ""}</span>
      <span className={cx(styles.code, styles.cell, styles[kind])}>{line ? line.tokens.length ? <Tokens tokens={line.tokens} /> : " " : ""}</span>
    </>
  );
}

function SplitRows({ display, style, onFold, path }: RowsProps) {
  const items = buildSplitDisplay(display);
  return (
    <div className={cx(styles.split, highlight.hl)} style={style} role="group" aria-label={`Diff of ${path}`}>
      {items.map((item) =>
        item.type === "fold" ? (
          <FoldRow key={`f${item.item.key}`} item={item.item} onFold={onFold} wide />
        ) : (
          <div key={item.key} className={styles.pair}>
            <Half line={item.pair.left} side="old" />
            <Half line={item.pair.right} side="new" />
          </div>
        ),
      )}
    </div>
  );
}

interface FoldRowProps {
  item: FoldItem;
  onFold: (key: string, step: FoldStep) => void;
  // Spans every column of a split grid.
  wide?: boolean;
}

// A run of unchanged lines. Tapping it opens the whole run; a long run also steps open EXPAND_STEP
// lines from the content above or below it.
function FoldRow({ item, onFold, wide }: FoldRowProps) {
  const { key, count, isTop, isBottom } = item;
  const stepped = count > EXPAND_STEP;
  return (
    <div className={cx(styles.fold, wide && styles.foldWide)}>
      <div className={styles.foldInner}>
        {stepped && !isTop ? (
          <button type="button" className={styles.step} aria-label={`Show the next ${EXPAND_STEP} lines`} onClick={() => onFold(key, "down")}>
            <Icon name="chevron-down" size={16} />
          </button>
        ) : null}
        <button type="button" className={styles.foldMain} onClick={() => onFold(key, "all")}>
          <Icon name="fold" size={15} />
          {count} unchanged {count === 1 ? "line" : "lines"}
        </button>
        {stepped && !isBottom ? (
          <button type="button" className={styles.step} aria-label={`Show the previous ${EXPAND_STEP} lines`} onClick={() => onFold(key, "up")}>
            <Icon name="chevron-up" size={16} />
          </button>
        ) : null}
      </div>
    </div>
  );
}
