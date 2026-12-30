import { afterEach, describe, expect, it, vi } from "vitest";

import { copyAtTap, lateCopier } from "./clipboard";

afterEach(() => {
  vi.unstubAllGlobals();
});

// Enough of a page for the copy made inside a tap; `allow` says whether the browser takes it.
function stubPage(allow: () => boolean) {
  const copied: string[] = [];
  const host = { textContent: "", style: { cssText: "" }, setAttribute: () => {}, addEventListener: () => {} };
  vi.stubGlobal("document", {
    createElement: () => host,
    createRange: () => ({ selectNodeContents: () => {} }),
    execCommand: () => {
      const ok = allow();
      if (ok) copied.push(host.textContent);
      return ok;
    },
    body: { appendChild: () => {}, removeChild: () => {} },
  });
  vi.stubGlobal("window", { getSelection: () => ({ removeAllRanges: () => {}, addRange: () => {} }) });
  return copied;
}

// The clipboard API as a secure page has it: it waits for the text its item promises.
function stubClipboard(refuse = false) {
  const written: string[] = [];
  class Item {
    constructor(readonly types: Record<string, Promise<Blob>>) {}
  }
  const write = vi.fn(async ([item]: Item[]) => {
    if (refuse) throw new Error("NotAllowedError");
    written.push(await (await item.types["text/plain"]).text());
  });
  vi.stubGlobal("ClipboardItem", Item);
  vi.stubGlobal("navigator", { clipboard: { write } });
  return { written, write };
}

describe("lateCopier", () => {
  it("hands the clipboard the read inside the tap", async () => {
    const { written, write } = stubClipboard();
    let deliver: (text: string) => void = () => {};
    const outcome = lateCopier(() => new Promise<string>((resolve) => (deliver = resolve)))();
    expect(write).toHaveBeenCalledTimes(1);
    deliver("the whole file");
    expect(await outcome).toBe("copied");
    expect(written).toEqual(["the whole file"]);
  });

  it("copies after the read where the clipboard API is missing and the browser allows it", async () => {
    vi.stubGlobal("navigator", {});
    const copied = stubPage(() => true);
    expect(await lateCopier(async () => "text")()).toBe("copied");
    expect(copied).toEqual(["text"]);
  });

  it("asks for another tap where the late copy is refused, and reads only once", async () => {
    vi.stubGlobal("navigator", {});
    let inTap = false;
    const copied = stubPage(() => inTap);
    const read = vi.fn(async () => "text");
    const copy = lateCopier(read);
    expect(await copy()).toBe("tap-again");
    inTap = true;
    const second = copy();
    // Copied before anything was awaited, so still inside the tap.
    expect(copied).toEqual(["text"]);
    expect(await second).toBe("copied");
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("copies after the read where the clipboard refuses", async () => {
    stubClipboard(true);
    vi.stubGlobal("navigator", { clipboard: { write: vi.fn().mockRejectedValue(new Error("refused")) } });
    const copied = stubPage(() => true);
    expect(await lateCopier(async () => "text")()).toBe("copied");
    expect(copied).toEqual(["text"]);
  });

  it("reports a read that failed, and reads again on the next tap", async () => {
    for (const secure of [true, false]) {
      vi.unstubAllGlobals();
      if (secure) stubClipboard();
      else vi.stubGlobal("navigator", {});
      stubPage(() => true);
      const read = vi.fn().mockRejectedValueOnce(new Error("gone")).mockResolvedValue("text");
      const copy = lateCopier(read);
      expect(await copy()).toBe("failed");
      expect(await copy()).toBe("copied");
      expect(read).toHaveBeenCalledTimes(2);
    }
  });
});

describe("copyAtTap", () => {
  // iOS refuses a copy made after an await, so the clipboard is not asked first.
  it("copies inside the call, without asking the clipboard", async () => {
    const copied = stubPage(() => true);
    const writeText = vi.fn(async () => {});
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const done = copyAtTap("now");
    expect(copied).toEqual(["now"]);
    expect(await done).toBe(true);
    expect(writeText).not.toHaveBeenCalled();
  });

  it("asks the clipboard where the browser refuses the copy inside the call", async () => {
    stubPage(() => false);
    const written: string[] = [];
    vi.stubGlobal("navigator", { clipboard: { writeText: async (text: string) => void written.push(text) } });
    expect(await copyAtTap("later")).toBe(true);
    expect(written).toEqual(["later"]);
  });
});
