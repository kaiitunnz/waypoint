"use client";

import { forwardRef, Fragment, MutableRefObject } from "react";

import { HighlightedText } from "@/components/HighlightedText";
import {
  rowCollapses,
  rowDescription,
  rowDescriptionPositions,
  rowHint,
  rowKey,
  rowLabel,
  rowSection,
  rowShowsDescription,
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
          const description = rowDescription(entry);
          const isWorkspace = rowSection(entry) === "workspace";
          const startsWorkspace =
            isWorkspace && rowSection(suggestions[index - 1]) === "dir";
          const collapses = rowCollapses(entry);
          const active = index === activeIndex;
          const label = (
            <span className="slash-name">
              <HighlightedText
                text={rowLabel(entry)}
                positions={entry.positions}
                breakAfterSlash={isWorkspace}
              />
            </span>
          );
          const descriptionLine = description && rowShowsDescription(entry, active) ? (
            <span className="slash-desc">
              <HighlightedText
                text={description}
                positions={rowDescriptionPositions(entry)}
              />
            </span>
          ) : null;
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
                  aria-selected={index === activeIndex}
                  className={`slash-suggestion${isWorkspace ? " path-row" : ""}${collapses ? " collapsing" : ""}${active ? " active" : ""}`}
                  onMouseDown={(event) => {
                    event.preventDefault();
                    onApply(index);
                  }}
                  onMouseEnter={() => onHover(index)}
                >
                  {collapses ? (
                    <>
                      <span className="slash-head">
                        {label}
                        {hint ? (
                          <span className="slash-hint" title={hint}>
                            {hint}
                          </span>
                        ) : null}
                      </span>
                      {descriptionLine}
                    </>
                  ) : (
                    <>
                      {label}
                      {descriptionLine}
                    </>
                  )}
                </button>
              </li>
            </Fragment>
          );
        })}
      </ul>
    );
  },
);
