"use client";

import { ServerScope } from "@/components/shell/ServerScope";
import { useAuth } from "@/lib/auth";

import { HostSwitcher } from "./HostSwitcher";

// On a page of one server, with more than one kept: which it is, and the way to another.
export function PageServer() {
  const { current, servers } = useAuth();
  if (servers.length < 2 || !current) return null;
  const button = <HostSwitcher page />;
  return (
    <ServerScope server={current.key} fallback={button}>
      {button}
    </ServerScope>
  );
}
