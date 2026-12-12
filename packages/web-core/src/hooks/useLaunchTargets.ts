"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  connectLaunchTarget,
  disconnectLaunchTarget,
  fetchLaunchTargetStatus,
  fetchMe,
  isAuthError,
} from "../api";
import { markTargetConnected, resolveActiveTargetId } from "../launchTargets";
import { readLaunchTarget, writeLaunchTarget } from "../store";
import type { LaunchTargetSummary } from "../types";

export interface SshConnectOutcome {
  connected: boolean;
  detail: string | null;
}

export interface LaunchTargetsState {
  targets: LaunchTargetSummary[];
  // The selected SSH launch target for this host; "" means the host itself.
  activeTargetId: string;
  selectTarget: (targetId: string) => void;
  // Reads a password-auth target's connection again; a target without a password does nothing.
  checkTarget: (targetId: string) => void;
  connect: (targetId: string, password: string) => Promise<SshConnectOutcome>;
  // Resolves to the failure message, or null once disconnected.
  disconnect: (targetId: string) => Promise<string | null>;
}

// SSH launch targets of the signed-in backend, the active one per host, and the
// password-auth connect flow. `onAuthFailure` must be stable.
export function useLaunchTargets(
  host: string,
  token: string,
  onAuthFailure?: () => void,
): LaunchTargetsState {
  const [targets, setTargets] = useState<LaunchTargetSummary[]>([]);
  const [activeTargetId, setActiveTargetId] = useState("");

  useEffect(() => {
    if (!host || !token) {
      return;
    }
    let active = true;
    fetchMe(host, token)
      .then((me) => {
        if (!active) return;
        setTargets(me.launch_targets);
        setActiveTargetId(resolveActiveTargetId(me.launch_targets, readLaunchTarget(host)));
      })
      .catch((fetchError) => {
        if (!active) return;
        if (isAuthError(fetchError)) onAuthFailure?.();
      });
    return () => {
      active = false;
      setTargets([]);
      setActiveTargetId("");
    };
  }, [host, token, onAuthFailure]);

  // A password-auth target may have lost its ControlMaster since the last look.
  // The connection is a fact about the target, so a check for any target updates the shared list.
  const checkTarget = useCallback(
    (targetId: string, isCurrent: () => boolean = () => true) => {
      if (!host || !token || !targetId) return;
      fetchLaunchTargetStatus(host, token, targetId)
        .then((status) => {
          if (isCurrent()) setTargets((current) => markTargetConnected(current, targetId, status.connected));
        })
        .catch((statusError) => {
          if (isCurrent() && isAuthError(statusError)) onAuthFailure?.();
        });
    },
    [host, token, onAuthFailure],
  );

  // Ask once when the shared target becomes active.
  const activeAuth = targets.find((target) => target.id === activeTargetId)?.auth ?? null;
  useEffect(() => {
    if (activeAuth !== "password") return;
    let active = true;
    checkTarget(activeTargetId, () => active);
    return () => {
      active = false;
    };
  }, [activeTargetId, activeAuth, checkTarget]);

  const selectTarget = useCallback(
    (targetId: string) => {
      writeLaunchTarget(host, targetId);
      setActiveTargetId(targetId);
    },
    [host],
  );

  const connect = useCallback(
    async (targetId: string, password: string): Promise<SshConnectOutcome> => {
      try {
        const result = await connectLaunchTarget(host, token, targetId, password);
        setTargets((current) => markTargetConnected(current, targetId, result.connected));
        return { connected: result.connected, detail: result.detail ?? null };
      } catch (connectError) {
        if (isAuthError(connectError)) {
          onAuthFailure?.();
        }
        return {
          connected: false,
          detail: connectError instanceof Error ? connectError.message : "failed to connect",
        };
      }
    },
    [host, token, onAuthFailure],
  );

  const disconnect = useCallback(
    async (targetId: string): Promise<string | null> => {
      try {
        await disconnectLaunchTarget(host, token, targetId);
        setTargets((current) => markTargetConnected(current, targetId, false));
        return null;
      } catch (disconnectError) {
        if (isAuthError(disconnectError)) {
          onAuthFailure?.();
          return null;
        }
        return disconnectError instanceof Error ? disconnectError.message : "failed to disconnect";
      }
    },
    [host, token, onAuthFailure],
  );

  const targetsRef = useRef(targets);
  useEffect(() => {
    targetsRef.current = targets;
  });
  const check = useCallback(
    (targetId: string) => {
      if (targetsRef.current.find((target) => target.id === targetId)?.auth === "password") checkTarget(targetId);
    },
    [checkTarget],
  );

  return useMemo(
    () => ({ targets, activeTargetId, selectTarget, checkTarget: check, connect, disconnect }),
    [targets, activeTargetId, selectTarget, check, connect, disconnect],
  );
}
