"use client";

import { useRef, useState } from "react";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { usageBars, usagePanelModel } from "@waypoint/web-core/session/usagePanel";
import type { SessionRecord } from "@waypoint/web-core/types";

import { UsagePanel } from "@/components/composer/UsagePanel";
import { useUsageRefresh } from "@/components/composer/useUsageRefresh";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { Meter, meterTone } from "@/components/ui/Meter";
import { cx } from "@/lib/cx";

import { WatchStopDialog } from "../watch/WatchControls";
import { useWatchControls } from "../watch/useWatchControls";
import { Section } from "./Section";
import styles from "./LimitsSection.module.css";
import { WatchRow } from "./WatchRow";

interface LimitsSectionProps {
  session: SessionRecord;
  catalog: BackendCatalog;
  onSession: (session: SessionRecord) => void;
}

export function LimitsSection({ session, catalog, onSession }: LimitsSectionProps) {
  const now = useServerNow(60_000);
  const [open, setOpen] = useState(false);
  const { refresh, refreshing } = useUsageRefresh(session, onSession);
  const controls = useWatchControls(session, onSession);
  const refreshButton = useRef<HTMLButtonElement>(null);
  const model = usagePanelModel(session, catalog);
  const bars = usageBars(model, now);
  const watch = model.contextWatch;
  if (bars.length === 0 && !watch) return null;

  return (
    <>
      <Section
        title="Context and limits"
        action={
          <span className={styles.actions}>
            <IconButton
              ref={refreshButton}
              label={refreshing ? "Refreshing usage" : "Refresh usage"}
              size="sm"
              className={styles.refresh}
              disabled={refreshing}
              onClick={() => void refresh()}
            >
              <Icon name="refresh" size={16} />
            </IconButton>
            {model.hasUsage ? (
              <Button variant="text" size="sm" onClick={() => setOpen(true)} aria-haspopup="dialog">
                Usage
              </Button>
            ) : null}
          </span>
        }
      >
        <ul className={styles.bars}>
          {bars.map((bar) => (
            <li key={bar.id} className={styles.bar}>
              <span className={styles.label}>{bar.label}</span>
              <span className={styles.value}>
                <b className={cx(bar.tone !== "good" && styles[bar.tone])}>{bar.percent !== null ? `${bar.percent}%` : "—"}</b>
                {bar.detail ? ` ${bar.detail}` : null}
              </span>
              <Meter
                value={bar.percent}
                tone={meterTone(bar.tone, bar.kind === "context" ? "working" : "calm")}
                label={bar.label}
                marks={bar.kind === "context" ? model.contextMarks : undefined}
                className={styles.meter}
              />
            </li>
          ))}
          {watch ? <WatchRow summary={watch} sessionId={session.id} now={now} controls={controls} attached={bars.some((bar) => bar.kind === "context")} /> : null}
        </ul>
      </Section>
      <Dialog open={open} onClose={() => setOpen(false)} title="Usage">
        <UsagePanel
          model={model}
          catalog={catalog}
          controls={controls}
          onRefresh={() => void refresh()}
          refreshing={refreshing}
        />
      </Dialog>
      <WatchStopDialog controls={controls} returnFocus={refreshButton} />
    </>
  );
}
