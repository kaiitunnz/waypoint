"use client";

import { Fragment, useEffect, type RefObject } from "react";

import { formatFileSize, typeTag } from "@waypoint/web-core/attachments";
import {
  rowCollapses,
  rowDescriptionPositions,
  rowHint,
  rowKey,
  rowLabel,
  rowSection,
  rowShownDescription,
  type SuggestionRow,
} from "@waypoint/web-core/composer-completions";
import type { FileMentionRow } from "@waypoint/web-core/hooks/use-file-mentions";
import { attachmentPictures } from "@waypoint/web-core/pictures";

import { FileName } from "@/components/ui/FileName";
import { FileThumb } from "@/components/ui/FileThumb";
import { HighlightedText } from "@/components/ui/HighlightedText";
import { Cut } from "@/components/ui/Reveal";
import { cx } from "@/lib/cx";

import styles from "./SuggestionMenu.module.css";

// The field points at the highlighted row by this id.
export function suggestionId(menuId: string, index: number): string {
  return `${menuId}-${index}`;
}

interface MenuProps {
  id: string;
  activeIndex: number;
  itemRefs: RefObject<Array<HTMLButtonElement | null>>;
  onApply: (index: number) => void;
  onHover: (index: number) => void;
}

// Rows keep the focus in the field, so they act on mouse down.
function rowProps(index: number, { id, activeIndex, itemRefs, onApply, onHover }: MenuProps) {
  return {
    ref: (node: HTMLButtonElement | null) => {
      itemRefs.current[index] = node;
    },
    id: suggestionId(id, index),
    type: "button" as const,
    role: "option",
    "aria-selected": index === activeIndex,
    onMouseDown: (event: { preventDefault: () => void }) => {
      event.preventDefault();
      onApply(index);
    },
    // A touch tap must not change the menu before mousedown: iOS reads a tap whose
    // hover handlers change content as a hover and skips the click.
    onPointerEnter: (event: { pointerType: string }) => {
      if (event.pointerType !== "touch") onHover(index);
    },
  };
}

interface CommandMenuProps extends MenuProps {
  suggestions: ReadonlyArray<SuggestionRow>;
  listRef: RefObject<HTMLUListElement | null>;
}

export function CommandMenu({ suggestions, listRef, ...menu }: CommandMenuProps) {
  return (
    <ul id={menu.id} className={styles.menu} role="listbox" aria-label="Completions" ref={listRef}>
      {suggestions.map((entry, index) => {
        const hint = rowHint(entry);
        const active = index === menu.activeIndex;
        const description = rowShownDescription(entry, active);
        const workspace = rowSection(entry) === "workspace";
        const collapses = rowCollapses(entry);
        const label = (
          <span className={cx(styles.name, "mono")}>
            <HighlightedText text={rowLabel(entry)} positions={entry.positions} path={entry.type === "workspace_path"} />
          </span>
        );
        const head = collapses ? (
          <span className={styles.head}>
            {label}
            {hint ? <Cut className={cx(styles.hint, "mono")} text={hint} mono /> : null}
          </span>
        ) : (
          label
        );
        return (
          <Fragment key={rowKey(entry)}>
            {workspace && rowSection(suggestions[index - 1]) === "dir" ? (
              <li role="presentation" className={styles.section}>
                Across workspace
              </li>
            ) : null}
            <li role="presentation">
              <button {...rowProps(index, menu)} className={cx(styles.row, collapses && styles.collapsing, active && styles.active)}>
                {head}
                {description ? (
                  <span className={styles.description}>
                    <HighlightedText text={description} positions={rowDescriptionPositions(entry)} />
                  </span>
                ) : null}
              </button>
            </li>
          </Fragment>
        );
      })}
    </ul>
  );
}

interface MentionMenuProps extends MenuProps {
  host: string;
  token: string;
  sessionId: string;
  mentions: ReadonlyArray<FileMentionRow>;
}

export function MentionMenu({ host, token, sessionId, mentions, ...menu }: MentionMenuProps) {
  const { activeIndex, itemRefs } = menu;
  useEffect(() => {
    itemRefs.current[activeIndex]?.scrollIntoView({ block: "nearest" });
  }, [activeIndex, itemRefs]);

  return (
    <ul id={menu.id} className={styles.menu} role="listbox" aria-label="Session files">
      {mentions.map(({ file, positions }, index) => {
        // Empty for a file that is not a picture.
        const [picture] = attachmentPictures([file], host, token, sessionId);
        return (
          <li key={file.id} role="presentation">
            <button {...rowProps(index, menu)} className={cx(styles.row, styles.file, index === menu.activeIndex && styles.active)}>
              <FileThumb className={styles.thumb} src={picture?.thumbnailUrl ?? null} fallback={picture?.url} />
              <span className={styles.fileText}>
                <FileName name={file.filename} positions={positions} className={styles.name} />
                <span className={styles.description}>
                  <span>{typeTag(file.filename, file.kind === "image")}</span>
                  <span>{formatFileSize(file.size)}</span>
                </span>
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
