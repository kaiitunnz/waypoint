"use client";

import { useEffect, useRef, useState } from "react";

import { NEEDS_HTTPS_SENTENCE, needsHttps } from "@waypoint/web-core/backendAddress";
import { errorSentence } from "@waypoint/web-core/errors";
import { pageDevice } from "@waypoint/web-core/hostPicker";
import { isServerName, SERVER_NAME_RULE } from "@waypoint/web-core/serverName";

import { useToast } from "@/components/ui/Toast";
import { connectServer } from "@/lib/auth";

export interface ConnectRequest {
  url: string;
  password: string;
  // What the picker called the server.
  name: string;
  // The Name field, and what it was filled with.
  typed: string;
  prefill: string;
}

// A sign-in form's Connect. A refusal is said at its field, and an address no server answers at in
// a toast. An attempt the person leaves, by closing the form or through `abandon`, moves nothing;
// `onConnected` runs where the form is still on screen after signing in.
export function useConnect(onConnected?: () => void) {
  const { toast, dismiss } = useToast();
  const [busy, setBusy] = useState(false);
  const [nameError, setNameError] = useState("");
  const [passwordError, setPasswordError] = useState("");
  const attempt = useRef<AbortController | null>(null);
  useEffect(() => () => attempt.current?.abort(), []);

  function clear() {
    setNameError("");
    setPasswordError("");
  }

  function abandon() {
    attempt.current?.abort();
    setBusy(false);
  }

  async function connect({ url, password, name, typed, prefill }: ConnectRequest) {
    const wanted = typed.trim();
    // A field left as it was filled asks nothing of the server's name.
    const asked = wanted === prefill ? "" : wanted;
    clear();
    if (asked && !isServerName(asked)) {
      setNameError(SERVER_NAME_RULE);
      return;
    }
    setBusy(true);
    dismiss("connect");
    const leaving = new AbortController();
    attempt.current = leaving;
    try {
      await connectServer({ url, password, name, typed: asked, left: leaving.signal });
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

  return { connect, clear, abandon, busy, nameError, passwordError };
}
