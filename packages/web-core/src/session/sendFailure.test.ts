import { describe, expect, it } from "vitest";

import { ApiError, AuthError } from "../api";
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
  const here = { tracked: true, away: false, mixed: false };

  it("keeps one that got no answer, and gives an answered one back to the box", () => {
    expect(sendUnanswered(lost)).toBe(true);
    expect(keepsFailedSend(lost, here)).toBe(true);
    expect(keepsFailedSend(refused, here)).toBe(false);
  });

  it("keeps an answered one the box cannot take back", () => {
    expect(keepsFailedSend(refused, { ...here, mixed: true })).toBe(true);
    expect(keepsFailedSend(refused, { ...here, away: true })).toBe(true);
  });

  it("keeps nothing untracked, signed out or backed out of", () => {
    expect(keepsFailedSend(lost, { ...here, tracked: false })).toBe(false);
    expect(keepsFailedSend(new AuthError(), { ...here, away: true })).toBe(false);
    expect(keepsFailedSend(new ConnectCancelled(), { ...here, mixed: true })).toBe(false);
  });
});
