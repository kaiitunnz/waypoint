import type { LaunchTargetSummary } from "./types";

// Returns `targets` unchanged (same array) when the target is missing or already
// in the requested state, so callers that depend on the array skip a refetch.
export function markTargetConnected(
  targets: LaunchTargetSummary[],
  targetId: string,
  connected: boolean,
): LaunchTargetSummary[] {
  const target = targets.find((candidate) => candidate.id === targetId);
  if (!target || target.connected === connected) {
    return targets;
  }
  return targets.map((candidate) =>
    candidate.id === targetId ? { ...candidate, connected } : candidate,
  );
}

// The stored target id when the backend still lists it, else "" (the host itself).
export function resolveActiveTargetId(
  targets: LaunchTargetSummary[],
  storedId: string,
): string {
  return targets.some((target) => target.id === storedId) ? storedId : "";
}

// Where a launch from an open session starts. A session on this host or on a target the
// backend still lists keeps its place; one on a target that is gone starts where the
// home does, and its folder, a path on that other machine, is not carried.
export function resolveSessionTarget(
  targets: LaunchTargetSummary[],
  sessionTargetId: string | null | undefined,
  homeTargetId: string,
): { targetId: string; keepsFolder: boolean } {
  if (!sessionTargetId) return { targetId: "", keepsFolder: true };
  return targets.some((target) => target.id === sessionTargetId)
    ? { targetId: sessionTargetId, keepsFolder: true }
    : { targetId: homeTargetId, keepsFolder: false };
}
