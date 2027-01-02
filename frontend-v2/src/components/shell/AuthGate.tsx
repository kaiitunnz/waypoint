"use client";

import type { ReactNode } from "react";

import { ErrorDialogsProvider } from "@/components/errors/ErrorDialogs";
import { LoginScreen } from "@/components/login/LoginScreen";
import { SwitcherProvider } from "@/components/sessions/SwitcherProvider";
import { useAuth } from "@/lib/auth";
import { ServerClock, ServerConnections, useDefaultServer } from "@/lib/server-connections";

import { AppShell } from "./AppShell";
import { ScopeAlive } from "./ScopeAlive";
import { ServerScope } from "./ServerScope";
import { Splash } from "./Splash";

// Shows the sign-in screen in place of the requested route until a server is signed in to,
// so a deep link survives signing in.
export function AuthGate({ children }: { children: ReactNode }) {
  const { ready, current, host } = useAuth();
  const server = useDefaultServer();
  if (!ready) {
    return <Splash />;
  }
  if (!server) {
    return <LoginScreen />;
  }
  return (
    <ScopeAlive>
      <ServerConnections />
      {/* The tab reaches its own server where it was left, which can differ from the saved address. */}
      <ServerClock host={server.key === current?.key ? host : server.url} />
      <ServerScope server={server.key}>
        <ErrorDialogsProvider>
          <SwitcherProvider>
            <AppShell>{children}</AppShell>
          </SwitcherProvider>
        </ErrorDialogsProvider>
      </ServerScope>
    </ScopeAlive>
  );
}
