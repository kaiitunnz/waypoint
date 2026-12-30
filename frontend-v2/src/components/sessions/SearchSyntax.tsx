"use client";

import { useEffect, useId, useRef, type KeyboardEvent } from "react";

import { trapTabFocus } from "@waypoint/web-core/keyboard";
import { searchSyntax } from "@waypoint/web-core/searchSyntax";
import { stepSelection } from "@waypoint/web-core/switcher";
import type { Backend } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { usePointerUI } from "@/lib/layout";

import styles from "./SearchSyntax.module.css";

interface SearchSyntaxProps {
  agents: Backend[];
  onPick: (example: string) => void;
  // Opened from the keyboard: the first example takes the focus.
  focusFirst: boolean;
}

// The session query syntax, each example a button that puts it in the search field.
export function SearchSyntax({ agents, onPick, focusFirst }: SearchSyntaxProps) {
  const pointer = usePointerUI();
  const root = useRef<HTMLDivElement>(null);
  const headings = useId();
  const groups = searchSyntax(agents);
  const examples = () => Array.from(root.current?.querySelectorAll<HTMLElement>("[data-example]") ?? []);

  // A sheet focuses its `data-autofocus` itself, and notes who had the focus first.
  useEffect(() => {
    if (focusFirst && pointer) examples()[0]?.focus({ preventScroll: true });
  }, [focusFirst, pointer]);

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    // A popover is portaled to the end of the page, so Tab would leave it; a sheet traps its own.
    if (pointer) trapTabFocus(event.nativeEvent, root.current, { tabStopsOnly: true });
    const rows = examples();
    const index = rows.indexOf(document.activeElement as HTMLElement);
    let next: number | null;
    switch (event.key) {
      case "ArrowDown":
        next = index < 0 ? 0 : stepSelection(index, 1, rows.length);
        break;
      case "ArrowUp":
        next = index < 0 ? rows.length - 1 : stepSelection(index, -1, rows.length);
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = rows.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    if (next !== null) rows[next]?.focus();
  }

  return (
    <div
      ref={root}
      className={styles.reference}
      onKeyDown={onKeyDown}
      // A click in a popover leaves the focus in the field it was opened from.
      onMouseDown={pointer ? (event) => event.preventDefault() : undefined}
    >
      {pointer ? <h2 className={styles.title}>Search syntax</h2> : null}
      {groups.map((group, groupIndex) => (
        <section key={group.title} aria-labelledby={`${headings}-${groupIndex}`}>
          <h3 id={`${headings}-${groupIndex}`} className={styles.heading}>
            {group.title}
          </h3>
          <ul className={styles.list}>
            {group.examples.map((example, index) => (
              <li key={example.syntax}>
                <button
                  type="button"
                  className={styles.example}
                  data-example
                  data-autofocus={focusFirst && groupIndex === 0 && index === 0 ? "" : undefined}
                  onClick={() => onPick(example.syntax)}
                >
                  <code className={styles.syntax}>{example.syntax}</code>
                  <span className={styles.description}>{example.description}</span>
                  <span className={styles.insert}>
                    <Icon name="insert" size={pointer ? 15 : 18} />
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
