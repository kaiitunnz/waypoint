"use client";

import type { ReactNode } from "react";

import { ASSISTANT_CONFIG_EXAMPLE, ASSISTANT_MARK } from "@waypoint/web-core/assistant";
import type { AssistantLoad } from "@waypoint/web-core/assistantStore";

import { ActionChip } from "@/components/ui/ActionChip";
import { PageHeader } from "@/components/ui/PageHeader";

import styles from "./AssistantPlaceholder.module.css";

function Mark() {
  return (
    <span className={styles.mark} aria-hidden="true">
      {ASSISTANT_MARK}
    </span>
  );
}

interface AssistantPlaceholderProps {
  load: Exclude<AssistantLoad, "ready">;
  onRetry: () => void;
  serverButton?: ReactNode;
}

export function AssistantPlaceholder({ load, onRetry, serverButton }: AssistantPlaceholderProps) {
  return (
    <>
      <PageHeader title="Assistant" titleExtra={serverButton} back={{ href: "/", label: "Sessions" }} />
      <div className={styles.state}>
        {load === "loading" ? (
          <p className={styles.detail} role="status">
            Loading assistant…
          </p>
        ) : null}
        {load === "disabled" ? (
          <>
            <Mark />
            <h2 className={styles.title}>No assistant configured</h2>
            <p className={styles.detail}>
              Add an <code>assistant</code> block to <code>waypoint.yaml</code> on the host and restart the backend.
            </p>
            <pre className={styles.example}>{ASSISTANT_CONFIG_EXAMPLE}</pre>
          </>
        ) : null}
        {load === "error" ? (
          <>
            <Mark />
            <h2 className={styles.title}>{"Couldn't load the assistant"}</h2>
            <p className={styles.detail} role="alert">
              Check that Waypoint is running, then retry.
            </p>
            <ActionChip icon="refresh" onClick={onRetry}>
              Retry
            </ActionChip>
          </>
        ) : null}
      </div>
    </>
  );
}
