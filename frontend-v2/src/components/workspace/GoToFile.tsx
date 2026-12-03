"use client";

import { revealRegionProps } from "@waypoint/web-core/revealField";
import { subsequencePositions } from "@waypoint/web-core/workspace/find";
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
    <div className={styles.field} {...revealRegionProps}>
      <SearchInput
        className={styles.input}
        value={explorer.filterQuery}
        onChange={(event) => explorer.setFilterQuery(event.target.value)}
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
      {explorer.filterQuery ? (
        <button type="button" className={styles.clear} aria-label="Clear" onClick={() => explorer.setFilterQuery("")}>
          <Icon name="close" size={16} />
        </button>
      ) : null}
    </div>
  );
}

export function FindResults() {
  const { explorer } = useWorkspace();
  const { find, gitFileMap } = explorer;
  const query = explorer.filterQuery.trim();
  if (find.error) return <p className={cx(styles.note, styles.error)}>{find.error}</p>;
  if (find.loading && find.matches.length === 0) return <p className={styles.note}>Searching…</p>;
  if (find.matches.length === 0) return <p className={styles.note}>No files match “{query}”.</p>;
  return (
    <ul className={styles.results} role="listbox" aria-label="Files found">
      {find.matches.map((match, index) => {
        const { name, dir } = splitDir(match.path);
        const status = gitFileMap.get(match.path);
        const active = index === find.active;
        return (
          <li key={match.path} role="option" aria-selected={active}>
            <button type="button" className={cx(styles.result, active && styles.active)} onClick={() => explorer.pickFindResult(match.path)}>
              <FileName name={name} positions={subsequencePositions(name, query)} className={styles.name} />
              {status ? <GitBadge badge={gitBadge(status)} /> : null}
              {dir ? <PathLabel dir={dir} base="" full={dir} className={styles.dir} /> : null}
            </button>
          </li>
        );
      })}
      {find.truncated ? <li className={styles.note}>More matches — refine the search.</li> : null}
    </ul>
  );
}
