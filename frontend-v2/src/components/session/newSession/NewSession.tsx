"use client";

import dynamic from "next/dynamic";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import { seedRecentCwdsFromHistory } from "@waypoint/web-core/launch/folders";
import type { SessionRecord } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { usePointerUI } from "@/lib/layout";
import { useSessionsData, useShellData } from "@/lib/shell-data";

// The form's code and its reads (`/api/me`, the session's variables) load on first use.
const SessionLauncher = dynamic(() => import("./SessionLauncher"), { ssr: false });

export interface NewSession {
  // False until the session has loaded: the form starts from it.
  available: boolean;
  open: () => void;
}

const NewSessionContext = createContext<NewSession | null>(null);

export function useNewSession(): NewSession {
  const value = useContext(NewSessionContext);
  if (!value) throw new Error("useNewSession needs a NewSessionProvider");
  return value;
}

export function NewSessionProvider({ value, children }: { value: NewSession; children: ReactNode }) {
  return <NewSessionContext.Provider value={value}>{children}</NewSessionContext.Provider>;
}

// The launch form over the session screen. Its state lives with the screen, so the form outlives the rail's
// drawer and the touch sheet that opened it; render `launcher` once. `fallbackFocus` finds where the focus
// goes when the form closes and the button that opened it has gone with its drawer or sheet.
export function useNewSessionLauncher(
  session: SessionRecord | null,
  fallbackFocus: () => HTMLElement | null,
): NewSession & { launcher: ReactNode } {
  const { host } = useShellData();
  const { sessions, schedules } = useSessionsData();
  const [opened, setOpened] = useState(false);
  const fallback = useRef(fallbackFocus);
  useEffect(() => {
    fallback.current = fallbackFocus;
  });
  const returnFocus = useMemo<RefObject<HTMLElement | null>>(
    () => ({
      get current() {
        return fallback.current();
      },
    }),
    [],
  );
  const open = useCallback(() => {
    // Folders the server knows join the recent folders, as on the home.
    if (sessions) seedRecentCwdsFromHistory(host, sessions, schedules);
    setOpened(true);
  }, [host, sessions, schedules]);
  const launcher =
    opened && session ? <SessionLauncher session={session} returnFocus={returnFocus} onClose={() => setOpened(false)} /> : null;
  return { available: session !== null, open, launcher };
}

// A quiet icon button; the brass stays with the form's Launch.
export function NewSessionButton({ onOpen }: { onOpen?: () => void }) {
  const { available, open } = useNewSession();
  const small = usePointerUI();
  return (
    <IconButton
      label="New session"
      size={small ? "sm" : "md"}
      disabled={!available}
      data-new-session=""
      onClick={(event) => {
        // Safari does not focus a clicked button, and the form returns the focus to what held it.
        event.currentTarget.focus();
        open();
        onOpen?.();
      }}
    >
      <Icon name="plus" size={small ? 18 : 20} />
    </IconButton>
  );
}
