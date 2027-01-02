"use client";

import { useEffect, useRef, useState } from "react";

import { NEEDS_HTTPS_SENTENCE, needsHttps } from "@waypoint/web-core/backendAddress";
import { errorSentence } from "@waypoint/web-core/errors";
import { pageDevice } from "@waypoint/web-core/hostPicker";
import { isServerName, SERVER_NAME_RULE } from "@waypoint/web-core/serverName";

import { useToast } from "@/components/ui/Toast";
import { connectServer } from "@/lib/auth";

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
      // No answer: fetch throws a TypeError, and a DOMException once the time is up. A SyntaxError
      // is a page where a server's answer should be, as at the app's own port.
      if (failure instanceof TypeError || failure instanceof DOMException || failure instanceof SyntaxError) {
        const message = needsHttps(url, pageDevice().protocol) ? NEEDS_HTTPS_SENTENCE : `Could not reach ${url}`;
        toast({ key: "connect", message, tone: "error" });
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
