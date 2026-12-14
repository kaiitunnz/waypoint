"use client";

import { forwardRef, Fragment, MutableRefObject } from "react";

import { HighlightedText } from "@/components/HighlightedText";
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

interface CommandSuggestionsProps {
  suggestions: ReadonlyArray<SuggestionRow>;
  activeIndex: number;
  itemRefs: MutableRefObject<Array<HTMLButtonElement | null>>;
  onApply: (index: number) => void;
  onHover: (index: number) => void;
}

export const CommandSuggestions = forwardRef<HTMLUListElement, CommandSuggestionsProps>(
  function CommandSuggestions(
    { suggestions, activeIndex, itemRefs, onApply, onHover },
    ref,
  ) {
    return (
      <ul className="slash-suggestions" role="listbox" ref={ref}>
        {suggestions.map((entry, index) => {
          const hint = rowHint(entry);
          const active = index === activeIndex;
          const description = rowShownDescription(entry, active);
          const isWorkspace = rowSection(entry) === "workspace";
          const startsWorkspace =
            isWorkspace && rowSection(suggestions[index - 1]) === "dir";
          const collapses = rowCollapses(entry);
          const label = (
            <span className="slash-name">
              <HighlightedText
                text={rowLabel(entry)}
                positions={entry.positions}
                breakAfterSlash={isWorkspace}
              />
            </span>
          );
          const head = collapses ? (
            <span className="slash-head">
              {label}
              {hint ? (
                <span className="slash-hint" title={hint}>
                  {hint}
                </span>
              ) : null}
            </span>
          ) : (
            label
          );
          return (
            <Fragment key={rowKey(entry)}>
              {startsWorkspace ? (
                <li role="presentation" className="slash-section">
                  Across workspace
                </li>
              ) : null}
              <li>
                <button
                  ref={(node) => {
                    itemRefs.current[index] = node;
                  }}
                  type="button"
                  role="option"
                  aria-selected={active}
                  className={`slash-suggestion${isWorkspace ? " path-row" : ""}${collapses ? " collapsing" : ""}${active ? " active" : ""}`}
                  onMouseDown={(event) => {
                    event.preventDefault();
                    onApply(index);
                  }}
                  // A touch tap must not change the menu before mousedown: iOS reads a tap
                  // whose hover handlers change content as a hover and skips the click.
                  onPointerEnter={(event) => {
                    if (event.pointerType !== "touch") onHover(index);
                  }}
                >
                  {head}
                  {description ? (
                    <span className="slash-desc">
                      <HighlightedText
                        text={description}
                        positions={rowDescriptionPositions(entry)}
                      />
                    </span>
                  ) : null}
                </button>
              </li>
            </Fragment>
          );
        })}
      </ul>
    );
  },
);
