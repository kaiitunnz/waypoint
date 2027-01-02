"use client";

import { useState } from "react";

import { EditServerDialog } from "@/components/hosts/EditServerDialog";
import { SettingsRow, SettingsSection } from "@/components/ui/Settings";
import { signOutServer } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

export function ServerSettings() {
  const { host, serverVersion, saved } = useShellData();
  // The field the Edit form opens at; null while it is closed.
  const [editing, setEditing] = useState<"name" | "address" | null>(null);
  return (
    <SettingsSection>
      <SettingsRow label="Name" detail={saved.name} onPress={() => setEditing("name")} />
      <SettingsRow label="Address" detail={addressOf(host)} mono onPress={() => setEditing("address")} />
      {serverVersion ? <SettingsRow label="Version" detail={serverVersion} /> : null}
      <SettingsRow label="Sign out" action onPress={() => signOutServer(saved.key)} />
      {editing ? <EditServerDialog server={saved} focus={editing} onClose={() => setEditing(null)} /> : null}
    </SettingsSection>
  );
}

function addressOf(host: string): string {
  try {
    return new URL(host).host;
  } catch {
    return host;
  }
}
