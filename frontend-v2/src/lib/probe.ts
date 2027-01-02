import { NEEDS_HTTPS_SENTENCE, needsHttps } from "@waypoint/web-core/backendAddress";
import type { ProbeStatus } from "@waypoint/web-core/hooks/useBackendProbe";
import { pageDevice } from "@waypoint/web-core/hostPicker";

export const PROBE_LABEL: Record<ProbeStatus, string> = {
  idle: "",
  checking: "Checking",
  reachable: "Reachable",
  unreachable: "Unreachable",
  "needs-https": NEEDS_HTTPS_SENTENCE,
};

// What a form says of an address nobody answers at.
export function unreachableSentence(url: string): string {
  return needsHttps(url, pageDevice().protocol) ? NEEDS_HTTPS_SENTENCE : `Could not reach ${url}`;
}
