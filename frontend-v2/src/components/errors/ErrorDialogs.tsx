"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { withConnection } from "@waypoint/web-core/errors";

import { SshConnectDialog } from "@/components/hosts/SshConnectDialog";
import type { Refusal } from "@/components/ui/ConfirmDialog";
import { RefusalDialog } from "@/components/ui/RefusalDialog";
import { useServerData } from "@/lib/server-connections";
import { useShellData } from "@/lib/shell-data";

export interface ConnectOptions {
  // What goes on once connected: "reconnect", "apply".
  verb: string;
  // The target, where the refusal may not name it.
  targetId?: string | null;
}

interface ErrorDialogs {
  // Says what cannot be done, why, and the way out.
  refuse: (refusal: Refusal) => void;
  // Runs `run`. Where its host needs a password first, asks for it, connects and runs it again;
  // rejects with `ConnectCancelled` where the person backs out.
  connected: <T>(run: () => Promise<T>, options: ConnectOptions) => Promise<T>;
}

// The dialogs stand above every server's scope, so a connect says which server's host it is for.
interface Dialogs {
  refuse: ErrorDialogs["refuse"];
  connected: <T>(serverKey: string, run: () => Promise<T>, options: ConnectOptions) => Promise<T>;
}

const ErrorDialogsContext = createContext<Dialogs | null>(null);

export function useErrorDialogs(): ErrorDialogs {
  const value = useContext(ErrorDialogsContext);
  if (!value) throw new Error("useErrorDialogs needs an ErrorDialogsProvider");
  const { key } = useShellData();
  return useMemo(
    () => ({ refuse: value.refuse, connected: <T,>(run: () => Promise<T>, options: ConnectOptions) => value.connected(key, run, options) }),
    [value, key],
  );
}

interface Asking {
  serverKey: string;
  targetId: string;
  verb: string;
  done: (connected: boolean) => void;
}

export function ErrorDialogsProvider({ children }: { children: ReactNode }) {
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [asking, setAsking] = useState<Asking | null>(null);
  const succeeded = useRef(false);
  // One dialog for a target, however many calls wait on it.
  const waiting = useRef<{ serverKey: string; targetId: string; answer: Promise<boolean> } | null>(null);
  const server = useServerData(asking?.serverKey ?? null)?.shell;
  const launchTargets = server?.launchTargets;

  const ask = useCallback(function next(serverKey: string, targetId: string, verb: string): Promise<boolean> {
    const current = waiting.current;
    // Another host's password is asked for after this one.
    if (current) {
      return current.serverKey === serverKey && current.targetId === targetId
        ? current.answer
        : current.answer.then(() => next(serverKey, targetId, verb));
    }
    succeeded.current = false;
    const answer = new Promise<boolean>((done) => setAsking({ serverKey, targetId, verb, done }));
    waiting.current = { serverKey, targetId, answer };
    return answer;
  }, []);

  const finish = useCallback((asked: Asking, connected: boolean) => {
    waiting.current = null;
    setAsking(null);
    asked.done(connected);
  }, []);
  // A server that has left, or whose sign-in ran out, is asked for nothing more.
  const left = asking !== null && (!server || server.standing === "signed-out");
  useEffect(() => {
    if (asking && left) finish(asking, false);
  }, [asking, left, finish]);

  const value = useMemo<Dialogs>(
    () => ({
      refuse: setRefusal,
      connected: (serverKey, run, { verb, targetId }) =>
        withConnection(run, async (named) => {
          const id = named ?? targetId;
          if (id) return ask(serverKey, id, verb);
          setRefusal({ title: "Not connected", detail: "Connect to the SSH host first." });
          return false;
        }),
    }),
    [ask],
  );

  const target = asking ? launchTargets?.targets.find((item) => item.id === asking.targetId) : null;
  return (
    <ErrorDialogsContext.Provider value={value}>
      {children}
      {asking && !left && launchTargets ? (
        <SshConnectDialog
          key={`${asking.serverKey} ${asking.targetId}`}
          targetName={target?.name ?? asking.targetId}
          verb={asking.verb}
          onConnect={async (password) => {
            const outcome = await launchTargets.connect(asking.targetId, password);
            succeeded.current = outcome.connected;
            return outcome;
          }}
          onClose={() => finish(asking, succeeded.current)}
        />
      ) : null}
      {refusal ? <RefusalDialog refusal={refusal} onClose={() => setRefusal(null)} /> : null}
    </ErrorDialogsContext.Provider>
  );
}
