"use client";

import { useState } from "react";

import { splitImages } from "@waypoint/web-core/attachments";
import type { TaskNotificationView } from "@waypoint/web-core/events";
import { useReportPreview } from "@waypoint/web-core/hooks/useReportPreview";
import {
  TASK_NOTIFICATION_BADGES,
  taskNoteTitle,
  taskStatusLamp,
} from "@waypoint/web-core/session/taskNotificationView";
import { taskNoteBody, taskNoteReport, type ReportPreviewState } from "@waypoint/web-core/session/taskNoteBody";
import type { EventRecord } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import { useSessionContext } from "../SessionContext";
import { Attachments } from "./Attachments";
import { EventTime } from "./EventTime";
import { FoldedText } from "./FoldedText";
import { Pictures } from "./Pictures";
import styles from "./TaskNote.module.css";
import { ToolGlyph } from "./ToolGlyph";

function ReportPreview({ state }: { state: ReportPreviewState | null }) {
  if (!state || state.status === "loading") return <p className={styles.caption}>Loading report…</p>;
  if (state.status === "error") return <p className={styles.caption}>Report preview unavailable. Open the full file.</p>;
  const { preview } = state;
  if (preview.binary || preview.content === null) return <p className={styles.caption}>Binary report. Open the full file.</p>;
  return (
    <>
      <FoldedText text={preview.content} className={styles.result} />
      {preview.truncated ? <p className={styles.caption}>Preview: first {Math.round(preview.content_bytes / 1024)} KB of the full report</p> : null}
    </>
  );
}

const CAPTIONS = {
  retained: "Preview shown. Full output attached below.",
  not_retained: "Preview. The rest was not retained.",
} as const;

export function TaskNote({ view, event }: { view: TaskNotificationView; event: EventRecord }) {
  const [open, setOpen] = useState(false);
  const credentials = useSessionContext();
  const badge = TASK_NOTIFICATION_BADGES[view.kind];
  const lamp = taskStatusLamp(view);
  const report = taskNoteReport(view, event);
  const { specs, reportSpec, inlineReports } = report;
  const { images, others } = splitImages(specs);
  const previewState = useReportPreview(credentials, reportSpec, open);
  const { usageParts, unavailable, hasBody, showLinks, supersedes, cutCaption } = taskNoteBody(view, report, previewState);

  const caption = (body: string | null, truncated: boolean) => {
    const kind = cutCaption(body, truncated);
    return kind ? <p className={styles.caption}>{CAPTIONS[kind]}</p> : null;
  };

  const header = (
    <>
      <ToolGlyph
        className={styles.glyph}
        glyph={badge.glyph}
        family={badge.family}
        // Without a summary the title already says the kind.
        {...(view.summary ? { role: "img", "aria-label": badge.label } : { "aria-hidden": true })}
      />
      <span className={styles.headline}>{taskNoteTitle(view)}</span>
      {lamp ? <span className={cx(styles.status, styles[lamp.tone])}>{lamp.label}</span> : null}
      <EventTime ts={event.ts} className={styles.time} />
    </>
  );

  return (
    <div className={styles.note}>
      {hasBody ? (
        <button
          type="button"
          className={cx(styles.head, styles.tap)}
          aria-expanded={open}
          data-lights-glyphs={open ? "always" : "focus"}
          onClick={() => setOpen(!open)}
        >
          {header}
          <Icon name={open ? "chevron-up" : "chevron-right"} size={14} strokeWidth={2} />
        </button>
      ) : (
        <div className={styles.head}>{header}</div>
      )}
      {open ? (
        <div className={styles.body}>
          {view.resultPreview && !supersedes(view.resultPreview) ? <FoldedText text={view.resultPreview} className={styles.result} /> : null}
          {caption(view.resultPreview, view.resultTruncated)}
          {view.event && !supersedes(view.event) ? <FoldedText text={view.event} className={styles.result} /> : null}
          {caption(view.event, view.eventTruncated)}
          {view.note ? <p className={styles.text}>{view.note}</p> : null}
          {caption(view.note, view.noteTruncated)}
          {usageParts.length > 0 ? <p className={styles.caption}>{usageParts.join(" · ")}</p> : null}
          {inlineReports.length > 0 || specs.length > 0 ? (
            <div className={styles.report}>
              <span className={styles.label}>{reportSpec !== null || inlineReports.length > 0 ? "Full report" : "Full output"}</span>
              {inlineReports.map((text, index) =>
                text.trim() ? (
                  <FoldedText key={index} text={text} className={styles.result} />
                ) : (
                  <p className={styles.caption} key={index}>
                    No output
                  </p>
                ),
              )}
              {reportSpec ? <ReportPreview state={previewState} /> : null}
              {showLinks ? (
                <>
                  <Pictures specs={images} place="tool" />
                  <Attachments specs={others} />
                </>
              ) : null}
            </div>
          ) : unavailable ? (
            <p className={styles.caption}>{unavailable}</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
