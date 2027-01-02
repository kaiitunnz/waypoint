"use client";

import { ServerScope } from "@/components/shell/ServerScope";
import { useAuth } from "@/lib/auth";

import { HostSwitcher } from "./HostSwitcher";

// On a page of one server, with more than one kept: which it is, and the way to another.
export function PageServer() {
  const { current, servers, token } = useAuth();
  if (servers.length < 2 || !current) return null;
  return (
    <ServerScope server={current.key} fallback={<HostSwitcher page of={token ? undefined : current} />}>
      <HostSwitcher page />
    </ServerScope>
  );
}
