"use client";

import { useId } from "react";

import { usePinnedHeading } from "@waypoint/web-core/hooks/usePinnedHeading";
import { useScrollToMoved } from "@waypoint/web-core/hooks/useScrollToMoved";
import { revealRegionProps } from "@waypoint/web-core/revealField";
import { ignoredNote, subsequencePositions, type IgnoredGroup } from "@waypoint/web-core/workspace/find";
import { gitBadge, splitDir } from "@waypoint/web-core/workspace/gitChanges";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { FileName } from "@/components/ui/FileName";
import { Icon } from "@/components/ui/Icon";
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
  if (find.status === "error") return <p className={cx(styles.note, styles.error)}>{find.error}</p>;
  if (find.status === "searching") return <p className={styles.note}>Searching…</p>;
  const { matches, ignored } = find;
  return (
    <div ref={list} className={styles.found}>
      {find.status === "empty" ? <p className={styles.note}>No files match “{query}”.</p> : null}
      {matches.length > 0 ? (
        <ul className={styles.results} role="listbox" aria-label="Files found">
          {matches.map((match, index) => (
            <FindResult key={match.path} path={match.path} query={query} active={index === find.active} />
          ))}
          {find.truncated ? <li className={styles.note}>First {matches.length} matches</li> : null}
        </ul>
      ) : null}
      {ignored ? <IgnoredResults group={ignored} query={query} first={matches.length} /> : null}
    </div>
  );
}

// The heading stays at the foot of the list while its group is below it, and brings the group up
// from there. It is a sibling of the lists, so that it can stick anywhere over them.
function IgnoredResults({ group, query, first }: { group: IgnoredGroup; query: string; first: number }) {
  const { explorer } = useWorkspace();
  const headingId = useId();
  const { topRef, footRef, pinned, bringUp } = usePinnedHeading();
  const note = ignoredNote(group, `First ${group.matches.length} matches`);
  return (
    <>
      <div ref={topRef} />
      <button
        type="button"
        id={headingId}
        className={cx(styles.heading, pinned && styles.pinned)}
        tabIndex={pinned ? 0 : -1}
        aria-disabled={!pinned}
        // The field keeps the focus, and a phone its keyboard.
        onMouseDown={(event) => event.preventDefault()}
        onClick={bringUp}
      >
        Ignored
        {group.matches.length > 0 ? <span className={styles.count}>{group.matches.length}</span> : null}
        {pinned ? <Icon name="chevron-down" size={14} strokeWidth={2} /> : null}
      </button>
      <div ref={footRef} />
      <ul className={styles.results} role="listbox" aria-labelledby={headingId}>
        {group.matches.map((match, index) => (
          <FindResult key={match.path} path={match.path} query={query} active={first + index === explorer.find.active} />
        ))}
        {note ? <li className={styles.note}>{note}</li> : null}
      </ul>
    </>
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
