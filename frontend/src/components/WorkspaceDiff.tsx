"use client";

import { type CSSProperties, Fragment, type ReactNode, useState } from "react";

import type { EventDiffPreview } from "@waypoint/web-core/events";
import type { HighlightToken } from "@waypoint/web-core/highlight";
import { useDiffView } from "@waypoint/web-core/hooks/useDiffView";
import { useElementWidth } from "@waypoint/web-core/hooks/useElementWidth";
import {
  EXPAND_STEP,
  buildSplitDisplay,
  chooseLayout,
  diffEmptyReason,
  diffRoom,
  type DiffLayout,
  type DiffRoom,
  type DisplayItem,
  type FoldItem,
  type FoldStep,
} from "@waypoint/web-core/workspace/diffView";

interface WorkspaceDiffProps {
  preview: EventDiffPreview;
  path: string;
}

export function WorkspaceDiff({ preview, path }: WorkspaceDiffProps) {
  const file = preview.files[0];
  const [containerRef, room] = useElementWidth<HTMLDivElement, DiffRoom>(diffRoom, "narrow");
  const [override, setOverride] = useState<DiffLayout | null>(null);
  const { rows, gutter, display, expand } = useDiffView(file?.diff ?? "", path);

  // v1 lets the reader pick Split at any width; only the default follows the container.
  const layout = chooseLayout(override, room === "wide" ? "wide" : "roomy");

  return (
    <div className="wp-diff" ref={containerRef}>
      <div className="wp-diff-toolbar">
        <span className="wp-diff-stat add">+{file?.additions ?? 0}</span>
        <span className="wp-diff-stat del">-{file?.deletions ?? 0}</span>
        {file?.truncated ? <span className="wp-diff-note">truncated</span> : null}
        <div className="wp-diff-layout">
          <button
            type="button"
            className={`wp-mode-btn${layout === "inline" ? " active" : ""}`}
            onClick={() => setOverride("inline")}
          >
            Inline
          </button>
          <button
            type="button"
            className={`wp-mode-btn${layout === "split" ? " active" : ""}`}
            onClick={() => setOverride("split")}
          >
            Split
          </button>
        </div>
      </div>
      <DiffBody
        emptyReason={diffEmptyReason(file, rows)}
        display={display}
        layout={layout}
        gutter={gutter}
        expand={expand}
      />
    </div>
  );
}

type Expand = (key: string, step: FoldStep) => void;

function DiffBody({
  emptyReason,
  display,
  layout,
  gutter,
  expand,
}: {
  emptyReason: string | null;
  display: DisplayItem[];
  layout: DiffLayout;
  gutter: string;
  expand: Expand;
}) {
  if (emptyReason !== null) {
    return <div className="wp-diff-empty">{emptyReason}</div>;
  }
  return layout === "split" ? (
    <SplitDiff display={display} gutter={gutter} expand={expand} />
  ) : (
    <InlineDiff display={display} gutter={gutter} expand={expand} />
  );
}

function InlineDiff({
  display,
  gutter,
  expand,
}: {
  display: DisplayItem[];
  gutter: string;
  expand: Expand;
}) {
  return (
    <div className="wp-diff-inline wp-hl" style={{ "--lnw": gutter } as CSSProperties}>
      {display.map((item, index) =>
        item.type === "fold" ? (
          <FoldRow key={`f${item.key}`} item={item} expand={expand} />
        ) : (
          <div className={`wp-diff-row ${item.row.kind}`} key={index}>
            <span className="wp-diff-ln">{item.row.oldNo ?? ""}</span>
            <span className="wp-diff-ln">{item.row.newNo ?? ""}</span>
            <span className="wp-diff-sign">
              {item.row.kind === "add" ? "+" : item.row.kind === "del" ? "-" : " "}
            </span>
            <span className="wp-diff-code">{renderCode(item.row.tokens)}</span>
          </div>
        ),
      )}
    </div>
  );
}

function SplitDiff({
  display,
  gutter,
  expand,
}: {
  display: DisplayItem[];
  gutter: string;
  expand: Expand;
}) {
  return (
    <div className="wp-diff-split wp-hl" style={{ "--lnw": gutter } as CSSProperties}>
      {buildSplitDisplay(display).map((item) =>
        item.type === "fold" ? (
          <FoldRow split key={`f${item.item.key}`} item={item.item} expand={expand} />
        ) : (
          <div className="wp-diff-srow" key={item.key}>
            <span className={`wp-diff-ln ${item.pair.left ? item.pair.left.kind : "blank"}`}>
              {item.pair.left?.oldNo ?? ""}
            </span>
            <span className={`wp-diff-scode ${item.pair.left ? item.pair.left.kind : "blank"}`}>
              {item.pair.left ? renderCode(item.pair.left.tokens) : ""}
            </span>
            <span className={`wp-diff-ln new ${item.pair.right ? item.pair.right.kind : "blank"}`}>
              {item.pair.right?.newNo ?? ""}
            </span>
            <span className={`wp-diff-scode ${item.pair.right ? item.pair.right.kind : "blank"}`}>
              {item.pair.right ? renderCode(item.pair.right.tokens) : ""}
            </span>
          </div>
        ),
      )}
    </div>
  );
}

// A single position-aware fold bar per gap: directional step buttons for the
// available direction(s) — ⤓ reveals downward from the block above, ⤒ reveals
// upward from the block below — a line count, and one Expand all. A short gap is
// a single full-width expand control.
function FoldRow({
  item,
  split,
  expand,
}: {
  item: FoldItem;
  split?: boolean;
  expand: Expand;
}) {
  const { key, count, isTop, isBottom } = item;
  const className = `wp-diff-fold${split ? " split" : ""}`;

  if (count <= EXPAND_STEP) {
    return (
      <div className={className}>
        <button
          type="button"
          className="wp-diff-fold-solo"
          onClick={() => expand(key, "all")}
        >
          <span className="wp-diff-fold-icon" aria-hidden="true">
            ⌄
          </span>
          Expand {count} unchanged {count === 1 ? "line" : "lines"}
        </button>
      </div>
    );
  }

  return (
    <div className={className}>
      <div className="wp-diff-fold-steps">
        {!isTop ? (
          <button
            type="button"
            className="wp-diff-fold-step"
            title="Show next lines"
            aria-label="Show next lines"
            onClick={() => expand(key, "down")}
          >
            ⌄
          </button>
        ) : null}
        {!isBottom ? (
          <button
            type="button"
            className="wp-diff-fold-step"
            title="Show previous lines"
            aria-label="Show previous lines"
            onClick={() => expand(key, "up")}
          >
            ⌃
          </button>
        ) : null}
      </div>
      <span className="wp-diff-fold-label">{count} unchanged lines</span>
      <button
        type="button"
        className="wp-diff-fold-all"
        onClick={() => expand(key, "all")}
      >
        Expand all
      </button>
    </div>
  );
}

function renderCode(tokens: HighlightToken[]): ReactNode {
  if (!tokens.length || tokens.every((token) => token.text === "")) return " ";
  return tokens.map((token, i) =>
    token.className ? (
      <span key={i} className={token.className}>
        {token.text}
      </span>
    ) : (
      <Fragment key={i}>{token.text}</Fragment>
    ),
  );
}
