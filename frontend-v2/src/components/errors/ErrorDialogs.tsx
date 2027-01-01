"use client";

import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";

import { withConnection } from "@waypoint/web-core/errors";

import { SshConnectDialog } from "@/components/hosts/SshConnectDialog";
import type { Refusal } from "@/components/ui/ConfirmDialog";
import { RefusalDialog } from "@/components/ui/RefusalDialog";
import { useShellData } from "@/lib/shell-data";

export interface ConnectOptions {
  // What goes on once connected, as the button says it: "reconnect", "apply".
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

const ErrorDialogsContext = createContext<ErrorDialogs | null>(null);

export function useErrorDialogs(): ErrorDialogs {
  const value = useContext(ErrorDialogsContext);
  if (!value) throw new Error("useErrorDialogs needs an ErrorDialogsProvider");
  return value;
}

interface Asking {
  targetId: string;
  verb: string;
  done: (connected: boolean) => void;
}

export function ErrorDialogsProvider({ children }: { children: ReactNode }) {
  const { launchTargets } = useShellData();
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [asking, setAsking] = useState<Asking | null>(null);
  const succeeded = useRef(false);
  // One dialog for a target, however many calls wait on it.
  const waiting = useRef<{ targetId: string; answer: Promise<boolean> } | null>(null);

  const ask = useCallback(function next(targetId: string, verb: string): Promise<boolean> {
    const current = waiting.current;
    // Another host's password is asked for after this one.
    if (current) return current.targetId === targetId ? current.answer : current.answer.then(() => next(targetId, verb));
    succeeded.current = false;
    const answer = new Promise<boolean>((done) => setAsking({ targetId, verb, done }));
    waiting.current = { targetId, answer };
    return answer;
  }, []);

  const value = useMemo<ErrorDialogs>(
    () => ({
      refuse: setRefusal,
      connected: (run, { verb, targetId }) =>
        withConnection(run, async (named) => {
          const id = named ?? targetId;
          if (id) return ask(id, verb);
          setRefusal({ title: "Not connected", detail: "Connect to the SSH host first." });
          return false;
        }),
    }),
    [ask],
  );

  const target = asking ? launchTargets.targets.find((item) => item.id === asking.targetId) : null;
  return (
    <ErrorDialogsContext.Provider value={value}>
      {children}
      {asking ? (
        <SshConnectDialog
          key={asking.targetId}
          targetName={target?.name ?? asking.targetId}
          verb={asking.verb}
          onConnect={async (password) => {
            const outcome = await launchTargets.connect(asking.targetId, password);
            succeeded.current = outcome.connected;
            return outcome;
          }}
          onClose={() => {
            waiting.current = null;
            setAsking(null);
            asking.done(succeeded.current);
          }}
        />
      ) : null}
      {refusal ? <RefusalDialog refusal={refusal} onClose={() => setRefusal(null)} /> : null}
    </ErrorDialogsContext.Provider>
  );
}
