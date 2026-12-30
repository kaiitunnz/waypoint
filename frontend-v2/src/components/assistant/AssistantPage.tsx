"use client";

import { useMemo } from "react";

import { assistantSettingsSource } from "@waypoint/web-core/assistant";
import { useAssistant } from "@waypoint/web-core/hooks/useAssistant";
import { useFocusRefresh } from "@waypoint/web-core/hooks/useFocusRefresh";

import type { AssistantSide } from "@/components/session/assistantSide";
import { SessionScreen } from "@/components/session/SessionScreen";
import type { SessionView } from "@/components/session/ViewSwitch";
import { SessionPresence } from "@/components/shell/SessionPresence";
import { handleAuthFailure } from "@/lib/auth";
import { useSessionsData, useShellData } from "@/lib/shell-data";

import { AssistantPlaceholder } from "./AssistantPlaceholder";

// Clear, switch and attach change the assistant's session id, so the screen is keyed by it.
export function AssistantPage({ initialView }: { initialView: SessionView }) {
  const { host, token, catalog } = useShellData();
  const { sessions } = useSessionsData();
  const { status, assistant, backends, reload, refresh, reset, attach, terminate, reattach, listThreads } = useAssistant({
    host,
    token,
    onAuthFailure: handleAuthFailure,
    sessions,
  });
  useFocusRefresh(() => void refresh(), status !== "loading");
  const settings = useMemo(() => assistantSettingsSource({ reset, attach, listThreads }, backends, catalog), [reset, attach, listThreads, backends, catalog]);
  const side = useMemo<AssistantSide | null>(
    () =>
      assistant && {
        supportsReattach: assistant.supports_reattach,
        threadId: assistant.native_thread_id,
        settings,
        reset: () => reset({}),
        terminate,
        reattach,
      },
    [assistant, settings, reset, terminate, reattach],
  );

  if (status === "ready" && assistant && side) {
    return (
      <>
        <SessionPresence id={assistant.session_id} />
        <SessionScreen key={assistant.session_id} id={assistant.session_id} initialView={initialView} assistant={side} />
      </>
    );
  }
  return <AssistantPlaceholder load={status === "ready" ? "loading" : status} onRetry={() => void reload()} />;
}
