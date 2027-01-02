"use client";

import type { ReactNode } from "react";

import { ErrorDialogsProvider } from "@/components/errors/ErrorDialogs";
import { LoginScreen } from "@/components/login/LoginScreen";
import { SwitcherProvider } from "@/components/sessions/SwitcherProvider";
import { useAuth } from "@/lib/auth";
import { ShellDataProvider } from "@/lib/shell-data";

import { AppShell } from "./AppShell";
import styles from "./AuthGate.module.css";

export function Splash() {
  return <div className={styles.splash} />;
}

// Shows the sign-in screen in place of the requested route until there is a token,
// so a deep link survives signing in.
export function AuthGate({ children }: { children: ReactNode }) {
  const auth = useAuth();
  if (!auth.ready) {
    return <Splash />;
  }
  if (!auth.token || !auth.current) {
    return <LoginScreen />;
  }
  return (
    <ShellDataProvider host={auth.host} token={auth.token} saved={auth.current}>
      <ErrorDialogsProvider>
        <SwitcherProvider>
          <AppShell>{children}</AppShell>
        </SwitcherProvider>
      </ErrorDialogsProvider>
    </ShellDataProvider>
  );
}
