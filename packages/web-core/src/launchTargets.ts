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

// Where a launch from an open session starts: a session on this host or on a target the backend
// still lists keeps its place, and one on a target that is gone starts where the home does.
export function resolveSessionTarget(
  targets: LaunchTargetSummary[],
  sessionTargetId: string | null | undefined,
  homeTargetId: string,
): string {
  if (!sessionTargetId) return "";
  return targets.some((target) => target.id === sessionTargetId) ? sessionTargetId : homeTargetId;
}

// Whether a launch target is the one the session runs on. Its folder is a path on that host and
// its variables live there, so "Same as this session" and the session's folder apply only there.
export function isSessionTarget(session: { launch_target_id?: string | null }, targetId: string): boolean {
  return targetId === (session.launch_target_id ?? "");
}
