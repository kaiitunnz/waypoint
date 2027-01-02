"use client";

// What a page shows in place of one server's content that it cannot show.

import { useState } from "react";

import type { SavedServer } from "@waypoint/web-core/servers";

import { AddServerDialog, type SignInStart } from "@/components/hosts/AddServerDialog";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageHeader } from "@/components/ui/PageHeader";
import { SettingsRow, SettingsSection } from "@/components/ui/Settings";

const BACK_HOME = { href: "/", label: "Sessions" };

function SignInNotice({ title, action, start, ask }: { title: string; action: string; start: SignInStart; ask?: boolean }) {
  // A sign-in that ran out is asked for at once.
  const [asking, setAsking] = useState(ask ?? false);
  return (
    <>
      <PageHeader title="Waypoint" back={BACK_HOME} />
      <EmptyState title={title} action={<Button onClick={() => setAsking(true)}>{action}</Button>} />
      {asking ? <AddServerDialog start={start} onClose={() => setAsking(false)} onConnected={() => setAsking(false)} /> : null}
    </>
  );
}

export function UnknownServer() {
  return <SignInNotice title="This link is for a server this device isn't signed in to." action="Add server" start={{ url: "", name: "" }} />;
}

export function SignedOutServer({ server }: { server: SavedServer }) {
  return <SignInNotice ask title={`Signed out of ${server.name}`} action="Sign in" start={{ url: server.url, name: server.name, serverKey: server.key }} />;
}

// The same, as a settings row.
export function SignInRow({ server }: { server: SavedServer }) {
  const [asking, setAsking] = useState(false);
  return (
    <>
      <SettingsSection>
        <SettingsRow label={`Sign in to ${server.name}`} onPress={() => setAsking(true)} />
      </SettingsSection>
      {asking ? (
        <AddServerDialog
          start={{ url: server.url, name: server.name, serverKey: server.key }}
          onClose={() => setAsking(false)}
          onConnected={() => setAsking(false)}
        />
      ) : null}
    </>
  );
}
