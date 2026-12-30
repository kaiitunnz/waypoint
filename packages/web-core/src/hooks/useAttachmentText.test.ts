import { describe, expect, it } from "vitest";

import { ApiError, AuthError } from "../api";
import { failedRead } from "./useAttachmentText";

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
