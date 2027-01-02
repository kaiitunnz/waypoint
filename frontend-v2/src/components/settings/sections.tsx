import type { ComponentType } from "react";

import { Appearance, SessionLists, TranscriptSettings } from "./DeviceSections";
import { LinkedServers } from "./links/LinkedServers";
import { ServerSettings } from "./ServerSettings";

// Device sections are this browser's own choices; server sections belong to the backend
// in use. A section renders one or more SettingsSections.
// No "use client": the route reads the ids on the server.
export type SettingsScope = "device" | "server";

export interface SettingsSectionSpec {
  // The section's anchor and its path under /settings.
  id: string;
  title: string;
  scope: SettingsScope;
  Component: ComponentType;
  // The component draws its own heading, to put an action beside it.
  ownTitle?: boolean;
}

// Each scope's sections show in this order.
export const SETTINGS_SECTIONS: SettingsSectionSpec[] = [
  { id: "appearance", title: "Appearance", scope: "device", Component: Appearance },
  { id: "session-lists", title: "Session lists", scope: "device", Component: SessionLists },
  { id: "transcript", title: "Transcript", scope: "device", Component: TranscriptSettings },
  { id: "general", title: "General", scope: "server", Component: ServerSettings },
  { id: "links", title: "Linked servers", scope: "server", Component: LinkedServers, ownTitle: true },
];

export const settingsSection = (id: string) => SETTINGS_SECTIONS.find((section) => section.id === id);
