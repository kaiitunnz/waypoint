"use client";

import { useState } from "react";

import { changesCountText, type ChangesSummary } from "@waypoint/web-core/session/changesSummary";
import { splitPath } from "@waypoint/web-core/workspacePaths";

import { Disclosure } from "@/components/session/cards/Disclosure";
import { PathLabel } from "@/components/session/cards/PathLabel";
import { Icon } from "@/components/ui/Icon";

import { Section } from "./Section";
import styles from "./ChangesSection.module.css";

const SHOWN = 5;

export function ChangesSection({ summary, onOpen }: { summary: ChangesSummary; onOpen: (path: string) => void }) {
  const [all, setAll] = useState(false);
  const files = all ? summary.files : summary.files.slice(0, SHOWN);
  return (
    <Section title="Changes" count={changesCountText(summary.count)}>
      {summary.count > 0 ? (
        <>
          <ul className={styles.files}>
            {files.map((file) => (
              <li key={file.path}>
                <button type="button" className={styles.file} aria-label={`Open the diff of ${file.path}`} onClick={() => onOpen(file.path)}>
                  <PathLabel {...splitPath(file.path)} full={file.path} className={styles.path} />
                  <span className={styles.letter} role="img" aria-label={LETTER_LABEL[file.letter]}>
                    {file.letter}
                  </span>
                  <Icon name="chevron-right" size={14} strokeWidth={2} />
                </button>
              </li>
            ))}
          </ul>
          {summary.count > SHOWN ? (
            <div className={styles.more}>
              <Disclosure open={all} total={summary.count} noun="files" onToggle={() => setAll(!all)} />
            </div>
          ) : null}
        </>
      ) : null}
    </Section>
  );
}

const LETTER_LABEL = { M: "Modified", A: "Added", D: "Deleted", R: "Renamed", C: "Copied", U: "Untracked" } as const;
