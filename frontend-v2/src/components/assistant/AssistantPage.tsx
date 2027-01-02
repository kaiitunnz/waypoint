"use client";

import { useCallback, useMemo, useState } from "react";

import { assistantSettingsSource } from "@waypoint/web-core/assistant";
import { useAssistant } from "@waypoint/web-core/hooks/useAssistant";
import { useFocusRefresh } from "@waypoint/web-core/hooks/useFocusRefresh";
import { serverRef } from "@waypoint/web-core/servers";
import { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import { serverHref } from "@waypoint/web-core/shellNav";

import { HostSwitcher } from "@/components/hosts/HostSwitcher";
import type { AssistantSide } from "@/components/session/assistantSide";
import { SessionScreen } from "@/components/session/SessionScreen";
import type { SessionView } from "@/components/session/ViewSwitch";
import { SessionPresence } from "@/components/shell/SessionPresence";
import { useAuth } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";
import { useServerRouter } from "@/lib/server-router";
import { useSessionsData, useShellData } from "@/lib/shell-data";

import { AssistantPlaceholder } from "./AssistantPlaceholder";

// Which server's assistant this is, and the way to another's.
function AssistantServer() {
  const router = useServerRouter();
  if (useAuth().servers.length < 2) return null;
  return <HostSwitcher page onSwitched={(server) => router.replace(serverHref("/assistant", serverRef(server)))} />;
}

// Clear, switch and attach change the assistant's session id, so the screen is keyed by it.
export function AssistantPage({ initialView }: { initialView: SessionView }) {
  const { host, token, catalog } = useShellData();
  const { sessions } = useSessionsData();
  const { status, assistant, backends, reload, refresh, reset, attach, terminate, reattach, listThreads } = useAssistant({
    host,
    token,
    sessions,
  });
  useFocusRefresh(() => void refresh(), status !== "loading");
  // The page outlives the screen a clear or switch replaces, so it holds the chosen view and what the
  // message box hands to the next one.
  const [view, setView] = useState(initialView);
  const [handoff] = useState(() => new ComposerHandoff());
  const pointer = usePointerUI();
  const currentId = assistant?.session_id;
  // On a pointer client, a clear or switch made here focuses the new conversation's message box.
  const replacing = useCallback(
    <Answer,>(call: () => Promise<Answer>) => handoff.duringReplacement(currentId, pointer, call),
    [handoff, currentId, pointer],
  );
  const settings = useMemo(
    () => ({
      ...assistantSettingsSource(
        { reset: (request) => replacing(() => reset(request)), attach: (request) => replacing(() => attach(request)), listThreads },
        backends,
        catalog,
      ),
      filesWaiting: () => handoff.filesWaiting,
    }),
    [replacing, reset, attach, listThreads, backends, catalog, handoff],
  );
  const side = useMemo<AssistantSide | null>(
    () =>
      assistant && {
        supportsReattach: assistant.supports_reattach,
        threadId: assistant.native_thread_id,
        settings,
        handoff,
        reset: () => replacing(() => reset({})),
        terminate,
        reattach,
      },
    [assistant, settings, handoff, replacing, reset, terminate, reattach],
  );

  if (status === "ready" && assistant && side) {
    return (
      <>
        <SessionPresence id={assistant.session_id} />
        <SessionScreen
          key={assistant.session_id}
          id={assistant.session_id}
          initialView={view}
          onViewChange={setView}
          assistant={side}
          headingExtra={<AssistantServer />}
        />
      </>
    );
  }
  return (
    <AssistantPlaceholder load={status === "ready" ? "loading" : status} onRetry={() => void reload()} serverButton={<AssistantServer />} />
  );
}
