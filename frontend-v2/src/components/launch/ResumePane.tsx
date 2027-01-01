"use client";

import { useEffect, useRef, useState } from "react";

import { isAuthError } from "@waypoint/web-core/api";
import type { BackendCatalog } from "@waypoint/web-core/backends";
import { humaniseBackend } from "@waypoint/web-core/backends";
import { errorSentence, refusalKind } from "@waypoint/web-core/errors";
import { envSummary } from "@waypoint/web-core/launch/env";
import { modelChoices } from "@waypoint/web-core/launch/models";
import { deleteThreadDetail, formatThreadTime, keptThread, threadEmptyHint, threadFilterOptions, type AgentThread, type KeptThread } from "@waypoint/web-core/launch/threads";

import { ActionChip } from "@/components/ui/ActionChip";
import { ChoiceField } from "@/components/ui/Choice";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { SearchInput } from "@/components/ui/Field";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { MenuButton } from "@/components/ui/MenuButton";
import { SwitchRow } from "@/components/ui/Settings";
import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { Disclosure, EnvField } from "./AdvancedFields";
import { transportOptions } from "./options";
import { threadKey, type ResumeState } from "./useResume";
import styles from "./ResumePane.module.css";

interface ResumePaneProps {
  resume: ResumeState;
  catalog: BackendCatalog;
  targetLabel: string | null;
  busy: boolean;
  // Leaves the form for a session.
  onOpenSession: (sessionId: string) => void;
}

const KEPT_TITLE = "Can't delete this thread";

// The interface, model and environment apply only when one agent is chosen.
export function ResumePane({ resume, catalog, targetLabel, busy, onOpenSession }: ResumePaneProps) {
  const pointer = usePointerUI();
  const { toast } = useToast();
  // The thread the dialog asks about and, once the server has kept it, why.
  const [deleting, setDeleting] = useState<{ thread: AgentThread; kept?: KeptThread } | null>(null);
  // The same thread's key, for a delete that ends after the person has left its dialog.
  const asking = useRef<string | null>(null);
  useEffect(() => () => void (asking.current = null), []);

  function ask(thread: AgentThread | null) {
    asking.current = thread && threadKey(thread);
    setDeleting(thread && { thread });
  }

  const openAction = (sessionId: string | null) =>
    sessionId ? { label: "Open session", onSelect: () => onOpenSession(sessionId) } : undefined;

  // Answers whether to close the dialog.
  async function remove(thread: AgentThread) {
    try {
      await resume.remove(thread);
    } catch (error) {
      if (isAuthError(error)) {
        handleAuthFailure();
        return true;
      }
      // The dialog offers another try for a delete that did not get through.
      if (!refusalKind(error) && asking.current === threadKey(thread)) throw error;
      const kept = keptThread(error);
      if (asking.current === threadKey(thread)) setDeleting({ thread, kept });
      else {
        const key = `thread-kept:${threadKey(thread)}`;
        toast({ key, message: `${KEPT_TITLE}. ${kept.detail}`, action: openAction(kept.sessionId), duration: null, stacked: true });
      }
      return false;
    }
    // A dialog that is up by now may ask about another thread.
    return asking.current === threadKey(thread);
  }

  const label = (agent: string) => humaniseBackend(agent, catalog);
  const filters = threadFilterOptions(resume.backends);
  const agent = resume.agent;

  const env = <EnvField entries={resume.envEntries} onChange={resume.setEnvEntries} disabled={busy} />;
  const settings = (
    <div className={pointer ? styles.grid : styles.rows}>
      {filters.length > 1 ? (
        <ChoiceField
          label="Agent"
          value={resume.filter}
          options={filters.map((filter) => ({
            value: filter,
            label: `${filter === "all" ? "All" : label(filter)}  ${resume.counts[filter] ?? 0} threads`,
          }))}
          onChange={resume.setFilter}
          disabled={busy}
        />
      ) : null}
      {agent && resume.transports.length > 1 ? (
        <ChoiceField
          label="Interface"
          value={resume.transport}
          options={transportOptions(resume.transports, catalog)}
          onChange={resume.setTransport}
          disabled={busy}
        />
      ) : null}
      {agent && resume.showModel && resume.models.options.length > 0 ? (
        <ChoiceField
          label="Model"
          value={resume.models.selected ?? ""}
          options={modelChoices(
            resume.models.options.filter((model) => !model.hidden),
            resume.models.selected,
          ).map((model) => ({ value: model.id, label: model.label }))}
          onChange={resume.models.setSelected}
          disabled={busy}
        />
      ) : null}
    </div>
  );

  return (
    <div className={styles.pane}>
      {settings}
      <div className={styles.rows}>
        <SwitchRow label="Replay history" checked={resume.importHistory} onChange={resume.setImportHistory} />
        {agent ? (
          pointer ? (
            <div className={styles.advanced}>
              <Disclosure title="Advanced" summary={envSummary(resume.envEntries) || "No environment overrides"}>
                {env}
              </Disclosure>
            </div>
          ) : (
            env
          )
        ) : null}
      </div>
      <SearchInput
        aria-label="Filter threads"
        placeholder="Filter threads"
        value={resume.query}
        onChange={(event) => resume.setQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape" && resume.query) {
            event.preventDefault();
            event.nativeEvent.stopImmediatePropagation();
            resume.setQuery("");
          }
        }}
      />
      {resume.loading && resume.threads.length === 0 ? <p className={styles.note}>Loading threads…</p> : null}
      {resume.listError ? (
        <LoadFailed line title="Couldn't load the threads" detail={errorSentence(resume.listError, "Something went wrong")} onRetry={resume.reload} />
      ) : null}
      {!resume.loading && !resume.listError && resume.threads.length === 0 ? (
        <p className={styles.note}>{resume.query.trim() ? "No threads match." : threadEmptyHint(resume.filter, catalog, targetLabel)}</p>
      ) : null}
      <ul className={styles.threads} role="radiogroup" aria-label="Threads">
        {resume.shown.map((thread) => {
          const selected = resume.selected === thread;
          return (
            <li key={threadKey(thread)} role="none" className={cx(styles.thread, selected && styles.selected)}>
              <button
                type="button"
                role="radio"
                aria-checked={selected}
                className={styles.threadButton}
                disabled={busy}
                onClick={() => resume.select(thread)}
              >
                <span className={cx(styles.radio, selected && styles.radioOn)} aria-hidden="true" />
                <span className={styles.threadBody}>
                  <span className={styles.threadHead}>
                    <span className={styles.threadTitle}>{thread.title}</span>
                    <time className={styles.time} dateTime={thread.updated_at}>
                      {formatThreadTime(thread.updated_at)}
                    </time>
                  </span>
                  {thread.preview ? <span className={styles.preview}>{thread.preview}</span> : null}
                  <span className={styles.meta}>
                    {resume.filter === "all" && resume.backends.length > 1 ? <span>{label(thread.backend)}</span> : null}
                    {thread.branch ? <span className={styles.branch}>{thread.branch}</span> : null}
                    {thread.repo_name ? <span>{thread.repo_name}</span> : null}
                  </span>
                </span>
              </button>
              {resume.canDelete(thread) ? (
                <span className={styles.menu}>
                  <MenuButton
                    label={`${thread.title} actions`}
                    title={thread.title}
                    size="sm"
                    items={[{ id: "delete", label: "Delete thread", tone: "danger" }]}
                    onSelect={() => ask(thread)}
                  />
                </span>
              ) : null}
            </li>
          );
        })}
      </ul>
      {pointer && resume.more > 0 ? (
        <ActionChip icon="chevron-down" onClick={resume.showMore} className={styles.more}>
          {resume.more} more threads
        </ActionChip>
      ) : null}
      {/* Keyed, so one thread's delete in flight does not show as another's. */}
      <ConfirmDialog
        key={deleting ? threadKey(deleting.thread) : "closed"}
        open={deleting !== null}
        title="Delete this thread?"
        detail={deleting ? deleteThreadDetail(deleting.thread) : ""}
        confirmLabel="Delete"
        busyLabel="Deleting…"
        failureTitle={KEPT_TITLE}
        refusal={
          deleting?.kept ? { title: KEPT_TITLE, detail: deleting.kept.detail, action: openAction(deleting.kept.sessionId) } : undefined
        }
        onConfirm={async () => (deleting ? remove(deleting.thread) : true)}
        onClose={() => ask(null)}
      />
    </div>
  );
}
