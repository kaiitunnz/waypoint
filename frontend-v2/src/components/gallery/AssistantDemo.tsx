"use client";

import { useState } from "react";

import type { AssistantSettingsSource, Backend } from "@waypoint/web-core/types";

import { AssistantFields } from "@/components/session/settings/AssistantFields";
import { useShellData } from "@/lib/shell-data";

const THREADS = [
  { id: "thread-1", title: "Personal Assistant", updatedAt: "2026-11-27T09:12:00Z", preview: "Plan the week" },
  { id: "thread-2", title: "Personal Assistant", updatedAt: "2026-11-20T18:40:00Z", preview: null },
];

// Stand-in state for the Assistant section, which only the assistant page can supply live.
export function AssistantDemo() {
  const { catalog } = useShellData();
  const [staged, setStaged] = useState<{ backend: Backend; transport: string | null; thread: string | null }>({
    backend: "claude_code",
    transport: null,
    thread: null,
  });
  const controller = {
    assistantBackend: staged.backend,
    assistantTransport: staged.transport,
    assistantThreadId: staged.thread,
    accountProfileId: null,
    setAssistantBackend: (backend: Backend) => setStaged({ backend, transport: null, thread: null }),
    setAssistantTransport: (transport: string) => setStaged((current) => ({ ...current, transport })),
    setAssistantThreadId: (thread: string | null) => setStaged((current) => ({ ...current, thread })),
  };
  const assistant: AssistantSettingsSource = {
    backends: catalog.all(),
    accountProfilesFor: () => [],
    onSwitchBackend: async () => undefined,
    onAttachThread: async () => undefined,
    listThreads: async () => THREADS,
  };
  const session = { backend: "claude_code" as Backend, transport: "claude_tty" };
  return <AssistantFields controller={controller} catalog={catalog} assistant={assistant} session={session} disabled={false} />;
}
