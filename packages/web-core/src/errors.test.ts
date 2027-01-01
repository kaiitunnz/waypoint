import { describe, expect, it, vi } from "vitest";

import { ApiError } from "./api";
import {
  ConnectCancelled,
  errorSentence,
  isAgentNotReady,
  NOT_READY_MESSAGE,
  OFFLINE_MESSAGE,
  refusalKind,
  titledSentence,
  withConnection,
} from "./errors";

const FALLBACK = "failed to save";

describe("errorSentence", () => {
  it("never shows the browser's wording for a request that did not reach the server", () => {
    for (const text of ["Load failed", "Failed to fetch", "NetworkError when attempting to fetch resource."]) {
      expect(errorSentence(new TypeError(text), FALLBACK)).toBe(OFFLINE_MESSAGE);
      // Hooks that keep only the message pass it on as a string or a plain Error.
      expect(errorSentence(text, FALLBACK)).toBe(OFFLINE_MESSAGE);
      expect(errorSentence(new Error(text), FALLBACK)).toBe(OFFLINE_MESSAGE);
    }
  });

  it("words a refusal by its code", () => {
    const refused = new ApiError("no pending approval request", 400, "s1", { code: "request-closed" });
    expect(errorSentence(refused, FALLBACK)).toBe("The agent no longer waits for this request.");
    const told = new ApiError("resolve the pending approval before answering", 409, null, { code: "waiting-on-dialog" });
    expect(errorSentence(told, FALLBACK)).toBe("Resolve the pending approval before answering.");
  });

  it("words a token detail from a server that names no code", () => {
    expect(errorSentence(new ApiError("ssh-master-required", 409), FALLBACK)).toBe("Connect to the SSH host first.");
    expect(errorSentence("cwd-not-found", FALLBACK)).toBe("Folder not found.");
  });

  it("makes the server's words a sentence", () => {
    expect(errorSentence(new ApiError("session not found", 404), FALLBACK)).toBe("Session not found.");
    expect(errorSentence(new ApiError("The session “X” still needs it.", 409), FALLBACK)).toBe("The session “X” still needs it.");
  });

  it("falls back for a token it does not know and for nothing at all", () => {
    for (const error of ["some-new-code", "", new Error(""), 42, null]) {
      expect(errorSentence(error, FALLBACK)).toBe("Failed to save.");
    }
  });

  it("recognises both not-ready details and no other conflict", () => {
    expect(isAgentNotReady(new ApiError("the agent is not ready for a reply to this question yet", 409))).toBe(true);
    expect(isAgentNotReady(new ApiError("the session is waiting on a dialog", 409))).toBe(true);
    expect(isAgentNotReady(new ApiError("session is not running; resume it to act on this question", 409))).toBe(false);
    expect(isAgentNotReady(new ApiError("question operation already in progress", 409))).toBe(false);
    expect(isAgentNotReady(new Error("409"))).toBe(false);
  });

  it("says when the agent is not ready yet", () => {
    expect(errorSentence(new ApiError("the agent is not ready for a reply to this question yet", 409), FALLBACK)).toBe(NOT_READY_MESSAGE);
  });
});

describe("refusalKind", () => {
  it("is the code the server names", () => {
    const blocked = new ApiError("the session is waiting on a dialog; respond to it first", 409, null, { code: "waiting-on-dialog" });
    expect(refusalKind(blocked)).toBe("waiting-on-dialog");
    // The code wins over the words, which read as not ready yet.
    expect(isAgentNotReady(blocked)).toBe(true);
  });

  it("reads the SSH detail of a server that names no code", () => {
    expect(refusalKind(new ApiError("ssh-master-required", 409))).toBe("ssh-master-required");
  });

  it("is refused where the server answered no", () => {
    expect(refusalKind(new ApiError("question is no longer open", 400))).toBe("refused");
    expect(refusalKind(new ApiError("session is not running", 409))).toBe("refused");
    expect(refusalKind(new ApiError("question operation already in progress", 409))).toBeNull();
  });

  it("is null where another try may go through", () => {
    expect(refusalKind(new TypeError("Load failed"))).toBeNull();
    for (const status of [408, 429, 500, 502]) {
      expect(refusalKind(new ApiError("x", status))).toBeNull();
    }
    expect(refusalKind(new ApiError("the agent is not ready for a reply to this question yet", 409))).toBeNull();
    expect(refusalKind(new Error("nothing to send"))).toBeNull();
  });
});

describe("withConnection", () => {
  const refused = () => new ApiError("ssh-master-required", 409, null, { code: "ssh-master-required", launchTargetId: "pw" });

  it("connects the host the refusal names and runs again", async () => {
    const run = vi.fn().mockRejectedValueOnce(refused()).mockResolvedValue("done");
    const connect = vi.fn().mockResolvedValue(true);
    await expect(withConnection(run, connect)).resolves.toBe("done");
    expect(connect).toHaveBeenCalledWith("pw");
    expect(run).toHaveBeenCalledTimes(2);
  });

  it("does not run again where the person backs out", async () => {
    const run = vi.fn().mockRejectedValue(refused());
    await expect(withConnection(run, async () => false)).rejects.toBeInstanceOf(ConnectCancelled);
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("leaves any other failure as it is", async () => {
    const error = new ApiError("no", 400);
    const connect = vi.fn();
    await expect(withConnection(() => Promise.reject(error), connect)).rejects.toBe(error);
    expect(connect).not.toHaveBeenCalled();
  });
});

describe("titledSentence", () => {
  it("heads the reason, and says the heading once where there is no other", () => {
    expect(titledSentence("Not saved", "Couldn't reach Waypoint.")).toBe("Not saved. Couldn't reach Waypoint.");
    expect(titledSentence("Not saved", errorSentence(null, "Not saved"))).toBe("Not saved.");
  });
});
