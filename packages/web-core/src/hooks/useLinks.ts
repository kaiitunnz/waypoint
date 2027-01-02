"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { checkLinks, fetchLinks, fetchServerHealth, type ServerHealth } from "../api";
import type { LinksResponse } from "../types";

// The server's links, read and then settled: the check finishes what was left unfinished and
// asks each linked server what it allows. A check that fails leaves what was read.
export async function readLinks(host: string, token: string, show: (links: LinksResponse | null) => void): Promise<void> {
  const links = await fetchLinks(host, token);
  show(links);
  if (!links?.links.length) return;
  try {
    show(await checkLinks(host, token));
  } catch {
    return;
  }
}

export interface Links {
  // Undefined until read; null from a server that knows no links.
  links: LinksResponse | null | undefined;
  failed: boolean;
  // Settles once the links are read; the check of the linked servers goes on after.
  reload: () => Promise<void>;
}

export function useLinks(host: string, token: string): Links {
  const [links, setLinks] = useState<LinksResponse | null>();
  const [failed, setFailed] = useState(false);
  // Only the newest read is shown.
  const latest = useRef(0);

  const reload = useCallback(() => {
    const read = ++latest.current;
    setFailed(false);
    return new Promise<void>((done) => {
      void readLinks(host, token, (next) => {
        if (latest.current === read) setLinks(next);
        done();
      })
        .catch(() => {
          if (latest.current === read) setFailed(true);
        })
        .finally(done);
    });
  }, [host, token]);

  useEffect(() => {
    void reload();
    return () => {
      latest.current += 1;
    };
  }, [reload]);

  return { links, failed, reload };
}

// A server that takes this long to say what it is reads as not answering.
const HEALTH_TIMEOUT_MS = 6000;

// What each address says without a sign-in, asked once while this is mounted; null where it did
// not answer, and none until it has.
export function useServerHealths(urls: readonly string[]): ReadonlyMap<string, ServerHealth | null> {
  const [healths, setHealths] = useState<ReadonlyMap<string, ServerHealth | null>>(new Map());
  const asked = useRef(new Set<string>());

  useEffect(() => {
    for (const url of urls) {
      if (asked.current.has(url)) continue;
      asked.current.add(url);
      void fetchServerHealth(url, AbortSignal.timeout(HEALTH_TIMEOUT_MS))
        .catch(() => null)
        .then((health) => setHealths((current) => new Map(current).set(url, health)));
    }
  }, [urls]);

  return healths;
}
