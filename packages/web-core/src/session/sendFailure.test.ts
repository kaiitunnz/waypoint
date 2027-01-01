import { describe, expect, it } from "vitest";

import { ApiError } from "../api";
import { ConnectCancelled } from "../errors";
import { isTrackedSend, keepsFailedSend, sendUnanswered } from "./sendFailure";

const refused = new ApiError("the session is waiting on a dialog", 409);
const lost = new TypeError("Failed to fetch");

describe("isTrackedSend", () => {
  const send = { immediate: true, shell: false, command: false, text: "hello" };

  it("tracks an immediate message or `!` command", () => {
    expect(isTrackedSend(send)).toBe(true);
    expect(isTrackedSend({ ...send, shell: true, text: "/bin/date" })).toBe(true);
  });

  it("leaves out a queued one and a `/` command", () => {
    expect(isTrackedSend({ ...send, immediate: false })).toBe(false);
    expect(isTrackedSend({ ...send, command: true })).toBe(false);
    expect(isTrackedSend({ ...send, text: "/compact" })).toBe(false);
  });
});

describe("keepsFailedSend", () => {
  it("keeps one that got no answer, and gives an answered one back to the box", () => {
    expect(sendUnanswered(lost)).toBe(true);
    expect(keepsFailedSend(lost, false)).toBe(true);
    expect(keepsFailedSend(refused, false)).toBe(false);
  });

  it("keeps an answered one the box cannot take back, but not one backed out of", () => {
    expect(keepsFailedSend(refused, true)).toBe(true);
    expect(keepsFailedSend(new ConnectCancelled(), true)).toBe(false);
  });
});
