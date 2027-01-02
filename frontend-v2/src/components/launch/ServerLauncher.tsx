"use client";

import { useEffect, type RefObject } from "react";

import { useLaunchContext } from "@waypoint/web-core/hooks/useLaunchContext";
import { seedRecentCwdsFromHistory } from "@waypoint/web-core/launch/folders";

import { ServerScope } from "@/components/shell/ServerScope";
import { useSessionsData, useShellData } from "@/lib/shell-data";

import { LaunchDialog, type LaunchRequest } from "./LaunchDialog";

interface ServerLauncherProps {
  server: string;
  request: LaunchRequest;
  onPickServer: (server: string) => void;
  onClose: () => void;
  returnFocus?: RefObject<HTMLElement | null>;
}

// The launch form on a server picked in it, read as it opens.
export function ServerLauncher({ server, ...props }: ServerLauncherProps) {
  return (
    <ServerScope server={server} fallback={null}>
      <Launcher {...props} />
    </ServerScope>
  );
}

function Launcher({ request, ...props }: Omit<ServerLauncherProps, "server">) {
  const { host, token, standing, launchTargets } = useShellData();
  const { sessions, schedules } = useSessionsData();
  const launch = useLaunchContext(host, token, launchTargets.targets, launchTargets.activeTargetId);
  // Folders the server knows join the recent folders.
  useEffect(() => {
    if (sessions) seedRecentCwdsFromHistory(host, sessions, schedules);
  }, [host, sessions, schedules]);
  // A form closes with its server's sign-in: nothing typed for one server goes to another.
  const signedOut = standing === "signed-out";
  const { onClose } = props;
  useEffect(() => {
    if (signedOut) onClose();
  }, [signedOut, onClose]);
  return signedOut ? null : <LaunchDialog request={request} launch={launch} fill {...props} />;
}
