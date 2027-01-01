"use client";

import { errorSentence } from "@waypoint/web-core/errors";

import { LoadFailed } from "@/components/ui/LoadFailed";
import { useSessionsData } from "@/lib/shell-data";

// Where a list of sessions would show, once the live list has failed to load.
export function SessionListFailed({ line, className }: { line?: boolean; className?: string }) {
  const { loadError, reload } = useSessionsData();
  if (!loadError) return null;
  return (
    <LoadFailed
      line={line}
      className={className}
      title={line ? "Couldn't load the sessions." : "Couldn't load the sessions"}
      detail={errorSentence(loadError, "Something went wrong")}
      onRetry={reload}
    />
  );
}
