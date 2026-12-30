import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, AuthError } from "../api";
import { failedRead, readAttachmentText } from "./useAttachmentText";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("readAttachmentText", () => {
  it("asks for the first 200 KB, the most the server gives", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ content: "" }), { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await readAttachmentText("h", "t", "s1", "a", new AbortController().signal);
    expect(fetch.mock.calls[0][0]).toBe("h/api/sessions/s1/attachments/a/preview?max_bytes=204800");
  });
});

describe("failedRead", () => {
  it("says a missing file is gone", () => {
    expect(failedRead(new ApiError("attachment not found", 404))).toEqual({ status: "gone" });
  });

  it("leaves an expired sign-in to the caller", () => {
    expect(failedRead(new AuthError("unauthorized"))).toBeNull();
  });

  it("shows any other failure with its message", () => {
    expect(failedRead(new ApiError("boom", 500))).toEqual({ status: "error", message: "boom" });
    expect(failedRead("offline")).toEqual({ status: "error", message: "failed to read the file" });
  });
});
