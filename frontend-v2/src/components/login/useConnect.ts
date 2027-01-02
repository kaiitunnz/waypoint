"use client";

import { useEffect, useRef, useState } from "react";

import { isNoAnswer } from "@waypoint/web-core/api";
import { errorSentence } from "@waypoint/web-core/errors";
import { isServerName, SERVER_NAME_RULE } from "@waypoint/web-core/serverName";

import { useToast } from "@/components/ui/Toast";
import { connectServer } from "@/lib/auth";
import { unreachableSentence } from "@/lib/probe";

// A sign-in form's Name, Password and Connect. The Name field shows `prefill` until edited. A
// refusal is said at its field, and an address no server answers at in a toast. An attempt the
// person leaves, by closing the form or through `abandon`, moves nothing; `onConnected` runs where
// the form is still on screen after signing in.
export function useConnect(prefill: string, onConnected?: () => void) {
  const { toast, dismiss } = useToast();
  // Null until edited.
  const [typedName, setTypedName] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [nameError, setNameError] = useState("");
  const [passwordError, setPasswordError] = useState("");
  const attempt = useRef<AbortController | null>(null);
  useEffect(() => () => attempt.current?.abort(), []);
  const serverName = typedName ?? prefill;

  function clearErrors() {
    setNameError("");
    setPasswordError("");
  }

  function abandon() {
    attempt.current?.abort();
    setBusy(false);
  }

  // Starts the form over for another address.
  function reset({ keepPassword = false }: { keepPassword?: boolean } = {}) {
    abandon();
    clearErrors();
    setTypedName(null);
    if (!keepPassword) setPassword("");
  }

  // `name` is what the picker called the server.
  async function connect(url: string, name: string) {
    const wanted = serverName.trim();
    // A name left as it was filled in asks for no rename.
    const typed = wanted === prefill ? "" : wanted;
    clearErrors();
    if (typed && !isServerName(typed)) {
      setNameError(SERVER_NAME_RULE);
      return;
    }
    setBusy(true);
    dismiss("connect");
    const leaving = new AbortController();
    attempt.current = leaving;
    try {
      await connectServer({ url, password, name, typed, left: leaving.signal });
      if (!leaving.signal.aborted) onConnected?.();
    } catch (failure) {
      if (leaving.signal.aborted) return;
      if (isNoAnswer(failure)) {
        toast({ key: "connect", message: unreachableSentence(url), tone: "error" });
      } else {
        setPasswordError(errorSentence(failure, "Login failed"));
      }
    } finally {
      if (!leaving.signal.aborted) setBusy(false);
    }
  }

  const fields = {
    serverName,
    onServerNameChange: (value: string) => {
      setTypedName(value);
      clearErrors();
    },
    nameError,
    password,
    onPasswordChange: (value: string) => {
      setPassword(value);
      clearErrors();
    },
    passwordError,
    busy,
  };

  return { fields, connect, abandon, clearErrors, reset };
}
