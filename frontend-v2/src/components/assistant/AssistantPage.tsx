"use client";

import { useCallback, useMemo, useState } from "react";

import { assistantSettingsSource } from "@waypoint/web-core/assistant";
import { useAssistant } from "@waypoint/web-core/hooks/useAssistant";
import { useFocusRefresh } from "@waypoint/web-core/hooks/useFocusRefresh";
import { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";

import type { AssistantSide } from "@/components/session/assistantSide";
import { SessionScreen } from "@/components/session/SessionScreen";
import type { SessionView } from "@/components/session/ViewSwitch";
import { SessionPresence } from "@/components/shell/SessionPresence";
import { handleAuthFailure } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";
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
  // The page outlives the screen a clear or switch replaces, so it holds the chosen view and what the
  // message box hands to the next one.
  const [view, setView] = useState(initialView);
  const [composer] = useState(() => new ComposerHandoff());
  const pointer = usePointerUI();
  const currentId = assistant?.session_id;
  // A clear or switch made here gives the new conversation's message box the focus.
  const replacing = useCallback(
    async <Answer,>(call: () => Promise<Answer>): Promise<Answer> => {
      const takeBack = currentId ? composer.expect(currentId, pointer) : undefined;
      try {
        return await call();
      } catch (error) {
        takeBack?.();
        throw error;
      }
    },
    [composer, currentId, pointer],
  );
  const settings = useMemo(
    () => ({
      ...assistantSettingsSource(
        { reset: (request) => replacing(() => reset(request)), attach: (request) => replacing(() => attach(request)), listThreads },
        backends,
        catalog,
      ),
      filesWaiting: () => composer.filesWaiting,
    }),
    [replacing, reset, attach, listThreads, backends, catalog, composer],
  );
  const side = useMemo<AssistantSide | null>(
    () =>
      assistant && {
        supportsReattach: assistant.supports_reattach,
        threadId: assistant.native_thread_id,
        settings,
        composer,
        reset: () => replacing(() => reset({})),
        terminate,
        reattach,
      },
    [assistant, settings, composer, replacing, reset, terminate, reattach],
  );

  if (status === "ready" && assistant && side) {
    return (
      <>
        <SessionPresence id={assistant.session_id} />
        <SessionScreen key={assistant.session_id} id={assistant.session_id} initialView={view} onViewChange={setView} assistant={side} />
      </>
    );
  }
  return <AssistantPlaceholder load={status === "ready" ? "loading" : status} onRetry={() => void reload()} />;
}
