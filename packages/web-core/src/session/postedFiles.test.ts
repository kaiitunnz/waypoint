import { describe, expect, it } from "vitest";

import { attachmentSpecsFor } from "../attachments";
import { ev } from "../test-helpers";
import type { EventRecord } from "../types";
import { cardKindOf } from "./cardKind";
import { sendUserFileInput } from "./cardText";
// The event `waypoint sessions post-files` stores; the backend's tests check it against this.
import fixture from "./postedFiles.fixtures.json";
import { buildTranscriptItems } from "./transcript";
import { runCallsOf } from "./turns";

const posted = fixture as unknown as EventRecord;

describe("posted files", () => {
  it("draws as sent files, with their names, caption and attachments", () => {
    expect(cardKindOf(posted)).toBe("send_file");
    expect(sendUserFileInput(posted)).toEqual({ files: ["chart.png", "report.pdf"], caption: "After the fix" });
    expect(attachmentSpecsFor(posted).map((spec) => spec.filename)).toEqual(["chart.png", "report.pdf"]);
  });

  it("stands between a shell call and its result without joining their run", () => {
    const call = ev(6, "tool_call", "", { item_id: "t1", tool_name: "Bash" });
    const result = ev(8, "tool_result", "ok", { item_id: "t1", tool_name: "Bash" });

    const items = buildTranscriptItems([call, posted, result]);

    expect(items.map((item) => item.kind)).toEqual(["tool_run", "pair"]);
    const [run, card] = items;
    expect(runCallsOf(run!)).toHaveLength(1);
    expect(runCallsOf(card!)).toHaveLength(0);
  });
});
