"use client";

import { useId } from "react";

import { useScrollToMoved } from "@waypoint/web-core/hooks/useScrollToMoved";
import { revealRegionProps } from "@waypoint/web-core/revealField";
import { ignoredNote, subsequencePositions } from "@waypoint/web-core/workspace/find";
import { gitBadge, splitDir } from "@waypoint/web-core/workspace/gitChanges";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { FileName } from "@/components/ui/FileName";
import { SearchInput } from "@/components/ui/Field";
import { cx } from "@/lib/cx";

import styles from "./GoToFile.module.css";
import { GitBadge } from "./GitBadge";
import { useWorkspace } from "./WorkspaceProvider";

// The "Go to file" field. Its results replace the tree below it while it holds a query.
export function GoToFileField() {
  const { explorer } = useWorkspace();
  return (
    <div {...revealRegionProps}>
      <SearchInput
        compact
        value={explorer.filterQuery}
        onChange={(event) => explorer.setFilterQuery(event.target.value)}
        onClear={() => explorer.setFilterQuery("")}
        onKeyDown={(event) => {
          // An empty field has nothing to clear, so Escape goes on to close what holds it.
          if (event.key === "Escape" && !explorer.filterQuery) return;
          explorer.onFilterKey(event);
        }}
        placeholder="Go to file"
        aria-label="Go to file"
        spellCheck={false}
        autoComplete="off"
        autoCapitalize="none"
        autoCorrect="off"
      />
    </div>
  );
}

export function FindResults() {
  const { explorer } = useWorkspace();
  const { find } = explorer;
  const query = explorer.filterQuery.trim();
  const list = useScrollToMoved<HTMLDivElement>(find.moveSeq);
  const headingId = useId();
  if (find.status === "error") return <p className={cx(styles.note, styles.error)}>{find.error}</p>;
  if (find.status === "searching") return <p className={styles.note}>Searching…</p>;
  const { matches, ignored } = find;
  const note = ignored ? ignoredNote(ignored, `First ${ignored.matches.length} matches`) : null;
  return (
    <div ref={list} className={styles.found}>
      {find.status === "empty" ? <p className={styles.note}>No files match “{query}”.</p> : null}
      <div role="listbox" aria-label="Files found">
        <ul role="presentation" className={styles.results}>
          {matches.map((match, index) => (
            <FindResult key={match.path} path={match.path} query={query} active={index === find.active} />
          ))}
          {find.truncated ? <li className={styles.note}>First {matches.length} matches</li> : null}
        </ul>
        {ignored ? (
          <div role="group" aria-labelledby={headingId}>
            <div id={headingId} className={styles.heading}>
              Ignored
              {ignored.matches.length > 0 ? <span className={styles.count}>{ignored.matches.length}</span> : null}
            </div>
            <ul role="presentation" className={styles.results}>
              {ignored.matches.map((match, index) => (
                <FindResult key={match.path} path={match.path} query={query} active={matches.length + index === find.active} />
              ))}
              {note ? <li className={styles.note}>{note}</li> : null}
            </ul>
          </div>
        ) : null}
      </div>
    </div>
  );
}

function FindResult({ path, query, active }: { path: string; query: string; active: boolean }) {
  const { explorer } = useWorkspace();
  const { name, dir } = splitDir(path);
  const status = explorer.gitFileMap.get(path);
  return (
    <li role="option" aria-selected={active}>
      <button type="button" className={cx(styles.result, active && styles.active)} onClick={() => explorer.pickFindResult(path)}>
        <FileName name={name} positions={subsequencePositions(name, query)} className={styles.name} />
        {status ? <GitBadge badge={gitBadge(status)} /> : null}
        {dir ? <PathLabel dir={dir} base="" full={dir} className={styles.dir} /> : null}
      </button>
    </li>
  );
}
