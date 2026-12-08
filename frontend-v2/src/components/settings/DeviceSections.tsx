"use client";

import { useConversationPreviews } from "@waypoint/web-core/hooks/useConversationPreviews";
import { TRIM_SIZES } from "@waypoint/web-core/session/trim";

import { PickerRow, SettingsSection, SwitchRow } from "@/components/ui/Settings";
import { useTheme } from "@/lib/theme";
import { useToolColoursOnFocus } from "@/lib/tool-colours";
import { useTrimSettings } from "@/lib/transcript-trim";

export function ThemeRow() {
  const { theme, setTheme } = useTheme();
  return (
    <PickerRow
      label="Theme"
      value={theme}
      onChange={setTheme}
      options={[
        { value: "dark", label: "Dark" },
        { value: "light", label: "Light" },
      ]}
    />
  );
}

export function Appearance() {
  return (
    <SettingsSection>
      <ThemeRow />
    </SettingsSection>
  );
}

export function SessionLists() {
  const [previews, setPreviews] = useConversationPreviews();
  return (
    <SettingsSection>
      <SwitchRow label="Conversation previews" checked={previews} onChange={setPreviews} />
    </SettingsSection>
  );
}

const TRIM_OPTIONS = TRIM_SIZES.map((value) => ({ value, label: Number(value).toLocaleString("en-US") }));

export function TranscriptSettings() {
  const [onFocus, setOnFocus] = useToolColoursOnFocus();
  const trim = useTrimSettings();
  return (
    <SettingsSection>
      <PickerRow
        label="Tool colours"
        value={onFocus ? "focus" : "always"}
        onChange={(next) => setOnFocus(next === "focus")}
        options={[
          { value: "always", label: "Always" },
          { value: "focus", label: "On focus" },
        ]}
      />
      <SwitchRow label="Trim long transcripts" checked={trim.enabled} onChange={trim.setEnabled} />
      {trim.enabled ? <PickerRow label="Events before trimming" value={trim.size} onChange={trim.setSize} options={TRIM_OPTIONS} /> : null}
    </SettingsSection>
  );
}
