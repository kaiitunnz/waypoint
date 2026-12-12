"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { seedRecentCwdsFromHistory } from "@waypoint/web-core/launch/folders";
import { sessionUnreadable } from "@waypoint/web-core/launch/sessionSource";
import type { SessionRecord } from "@waypoint/web-core/types";

import { useToast } from "@/components/ui/Toast";
import { useSessionsData, useShellData } from "@/lib/shell-data";

// A page opened before a redeploy can no longer fetch the chunk: it closes the form and says why.
function LauncherUnavailable({ onClose }: { onClose: () => void }) {
  const { toast } = useToast();
  const reported = useRef(false);
  useEffect(() => {
    if (reported.current) return;
    reported.current = true;
    toast({ message: "Couldn't load the new session form. Reload the page.", tone: "error" });
    onClose();
  }, [toast, onClose]);
  return null;
}

// The form's code and its reads (`/api/me`, the session's variables) load on first use.
const SessionLauncher = dynamic(
  () => import("./SessionLauncher").catch(() => ({ default: LauncherUnavailable })),
  { ssr: false },
);

// The launch form over the session screen. Its state lives with the screen, so the form outlives the rail's
// drawer and the touch sheet that opened it; render `launcher` once. `fallbackFocus` finds where the focus goes
// when the form closes and the button that opened it has gone with its drawer or sheet.
export function useNewSession(
  sessionId: string,
  session: SessionRecord | null,
  // How the session's own read ended without a record: a 404, or another failure that the screen retries.
  failure: "missing" | "failed" | null,
  fallbackFocus: () => HTMLElement | null,
): { open: () => void; launcher: ReactNode } {
  const { host } = useShellData();
  const { sessions, schedules } = useSessionsData();
  const known = session ?? sessions?.find((item) => item.id === sessionId) ?? null;
  const unreadable = sessionUnreadable({
    known: known !== null,
    missing: failure === "missing",
    failed: failure !== null,
    listed: sessions !== null,
  });
  const latest = useRef({ known, unreadable, sessions, schedules });
  useLayoutEffect(() => {
    latest.current = { known, unreadable, sessions, schedules };
  });
  // The record the form opened on, which it keeps while the session streams on. A form opened before the
  // session or its list had answered waits, and takes the first record that arrives.
  const [opened, setOpened] = useState<{ session: SessionRecord | null; waiting: boolean } | null>(null);
  if (opened?.waiting && (known || unreadable)) setOpened({ session: known, waiting: false });
  const returnFocus = useRef<HTMLElement | null>(null);
  const open = useCallback(() => {
    const now = latest.current;
    // Folders the server knows join the recent folders, as on the home.
    if (now.sessions) seedRecentCwdsFromHistory(host, now.sessions, now.schedules);
    returnFocus.current = fallbackFocus();
    setOpened({ session: now.known, waiting: !now.known && !now.unreadable });
  }, [host, fallbackFocus]);
  const close = useCallback(() => setOpened(null), []);
  // The same element between renders, so the screen's stream does not render the form.
  const launcher = useMemo(
    () =>
      opened ? (
        <SessionLauncher session={opened.session} waiting={opened.waiting} returnFocus={returnFocus} onClose={close} />
      ) : null,
    [opened, close],
  );
  return { open, launcher };
}
