"use client";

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
      title="Couldn't load the sessions"
      error={loadError}
      onRetry={reload}
    />
  );
}
