"use client";

import { useState } from "react";

import { canResumeAssistantThread } from "@waypoint/web-core/assistant";
import { agentTransports, humaniseBackend, launchableAgents, transportLabel, type BackendCatalog } from "@waypoint/web-core/backends";
import type { SessionSettingsController } from "@waypoint/web-core/hooks/useSessionSettings";
import { replacementTransport } from "@waypoint/web-core/session/settingsChanged";
import { formatRelativeTime } from "@waypoint/web-core/usage";
import type { AssistantSettingsSource, AssistantThreadOption, Backend, SessionRecord } from "@waypoint/web-core/types";

import { ChoiceRow, type ChoiceOption } from "@/components/ui/Choice";
import { SettingsSection } from "@/components/ui/Settings";

type AssistantController = Pick<
  SessionSettingsController,
  "assistantBackend" | "assistantTransport" | "assistantThreadId" | "accountProfileId" | "setAssistantBackend" | "setAssistantTransport" | "setAssistantThreadId"
>;

interface AssistantFieldsProps {
  controller: AssistantController;
  catalog: BackendCatalog;
  assistant: AssistantSettingsSource;
  session: Pick<SessionRecord, "backend" | "transport">;
  disabled: boolean;
}

// Changing any of these replaces the assistant's conversation, which is kept as an exited session.
export function AssistantFields({ controller, catalog, assistant, session, disabled }: AssistantFieldsProps) {
  const { assistantBackend, assistantTransport, assistantThreadId, accountProfileId } = controller;
  const backend: Backend = assistantBackend ?? session.backend;
  const agents = launchableAgents(
    assistant.backends.map((descriptor) => descriptor.id),
    catalog,
  );
  const transports = assistantBackend ? agentTransports(assistantBackend, catalog) : [];
  // A thread belongs to one agent and profile, so a list read for another is not used.
  const listKey = `${backend}:${accountProfileId ?? ""}`;
  const [loaded, setLoaded] = useState<{ key: string; threads: AssistantThreadOption[] } | null>(null);
  const threads = loaded?.key === listKey ? loaded.threads : null;
  const loadThreads = () => {
    if (threads !== null) return;
    void assistant
      .listThreads(backend, accountProfileId)
      .then((list) => setLoaded({ key: listKey, threads: list }))
      .catch(() => setLoaded({ key: listKey, threads: [] }));
  };

  const agentOptions: ChoiceOption[] = agents.map((id) => ({ value: id, label: humaniseBackend(id, catalog) }));
  const transportOptions: ChoiceOption[] = transports.map((id) => ({ value: id, label: transportLabel(id, catalog) ?? id }));
  const threadOptions: ChoiceOption[] = [
    { value: "", label: "New conversation" },
    ...(threads ?? []).map((thread) => ({
      value: thread.id,
      label: thread.title,
      identity: [thread.updatedAt ? formatRelativeTime(thread.updatedAt) : null, thread.preview].filter(Boolean).join(" · ") || undefined,
    })),
  ];
  const selectedThread = assistantThreadId ?? "";
  // The staged thread shows even before the list has loaded.
  if (selectedThread && !threadOptions.some((option) => option.value === selectedThread)) {
    threadOptions.push({ value: selectedThread, label: selectedThread });
  }

  return (
    <SettingsSection title="Assistant">
      <ChoiceRow label="Agent" value={backend} options={agentOptions} onChange={(value) => controller.setAssistantBackend(value as Backend)} disabled={disabled} staged={backend !== session.backend} />
      {transports.length > 1 ? (
        <ChoiceRow
          label="Interface"
          value={replacementTransport(session, backend, assistantTransport, catalog)}
          options={transportOptions}
          onChange={controller.setAssistantTransport}
          disabled={disabled}
          staged={assistantTransport !== null && assistantTransport !== session.transport}
        />
      ) : null}
      {canResumeAssistantThread(assistant.backends, backend) ? (
        <ChoiceRow label="Resume thread" value={selectedThread} options={threadOptions} onChange={(value) => controller.setAssistantThreadId(value || null)} onOpen={loadThreads} disabled={disabled} staged={selectedThread !== ""} />
      ) : null}
    </SettingsSection>
  );
}
