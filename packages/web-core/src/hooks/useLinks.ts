"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { checkLinks, fetchLinks } from "../api";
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
  reload: () => Promise<void>;
}

export function useLinks(host: string, token: string): Links {
  const [links, setLinks] = useState<LinksResponse | null>();
  const [failed, setFailed] = useState(false);
  // Only the newest read is shown.
  const latest = useRef(0);

  const reload = useCallback(async () => {
    const read = ++latest.current;
    setFailed(false);
    try {
      await readLinks(host, token, (next) => {
        if (latest.current === read) setLinks(next);
      });
    } catch {
      if (latest.current === read) setFailed(true);
    }
  }, [host, token]);

  useEffect(() => {
    void reload();
    return () => {
      latest.current += 1;
    };
  }, [reload]);

  return { links, failed, reload };
}
