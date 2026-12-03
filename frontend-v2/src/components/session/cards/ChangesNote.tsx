"use client";

import { parseEvent } from "@waypoint/web-core/events";
import { diffStatSides } from "@waypoint/web-core/session/diffStat";
import type { EventRecord } from "@waypoint/web-core/types";

import { DiffBlock } from "./DiffBlock";
import { DiffStat } from "./DiffStat";
import { EventTime } from "./EventTime";
import { RunLine } from "./RunLine";

export function ChangesNote({ event, defaultOpen }: { event: EventRecord; defaultOpen?: boolean }) {
  const preview = parseEvent(event).diffPreview;
  if (!preview) return null;
  return (
    <RunLine
      defaultOpen={defaultOpen}
      phrase={event.text || "Changes"}
      stats={
        diffStatSides({ additions: preview.totalAdditions, deletions: preview.totalDeletions }).length > 0 ? (
          <DiffStat additions={preview.totalAdditions} deletions={preview.totalDeletions} />
        ) : undefined
      }
      trailing={<EventTime ts={event.ts} />}
    >
      <DiffBlock preview={preview} headers />
    </RunLine>
  );
}
