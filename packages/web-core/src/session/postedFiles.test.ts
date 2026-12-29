import { describe, expect, it } from "vitest";

import { attachmentSpecsFor } from "../attachments";
import type { EventRecord } from "../types";
import { cardKindOf } from "./cardKind";
import { sendUserFileInput } from "./cardText";
// The event `waypoint sessions post-files` stores; the backend's tests check it against this.
import fixture from "./postedFiles.fixtures.json";

const posted = fixture as unknown as EventRecord;

describe("posted files", () => {
  it("draws as sent files, with their names, caption and attachments", () => {
    expect(cardKindOf(posted)).toBe("send_file");
    expect(sendUserFileInput(posted)).toEqual({ files: ["chart.png", "report.pdf"], caption: "After the fix" });
    expect(attachmentSpecsFor(posted).map((spec) => spec.filename)).toEqual(["chart.png", "report.pdf"]);
  });
});
