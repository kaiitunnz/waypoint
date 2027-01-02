"use client";

import { useShowsServer } from "@/components/shell/ShowsServer";
import { useStaleWord } from "@/components/shell/useStaleWord";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { useSessionsData, useShellData } from "@/lib/shell-data";

// Where a list of sessions would show, once the live list has failed to load.
export function SessionListFailed({ line, className }: { line?: boolean; className?: string }) {
  const { loadError, reload } = useSessionsData();
  const { saved } = useShellData();
  const shows = useShowsServer();
  // A server not heard from says so on its own.
  const stale = useStaleWord();
  if (!loadError || stale) return null;
  return (
    <LoadFailed
      line={line}
      className={className}
      title={shows ? `Couldn't load the sessions of ${saved.name}` : "Couldn't load the sessions"}
      error={loadError}
      onRetry={reload}
    />
  );
}
