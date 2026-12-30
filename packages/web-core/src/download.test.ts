import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { saveFile } from "./download";

interface FakeLink {
  href: string;
  download: string;
  rel: string;
  clicked: boolean;
  click(): void;
  remove(): void;
}

let links: FakeLink[] = [];
const fetched = vi.fn<(url: string) => Promise<Response>>();

function share(impl: () => Promise<void>, can = true) {
  const sharing = vi.fn(impl);
  vi.stubGlobal("navigator", { share: sharing, canShare: () => can });
  return sharing;
}

beforeEach(() => {
  links = [];
  fetched.mockReset();
  fetched.mockImplementation(async () => new Response("bytes", { headers: { "content-type": "image/png" } }));
  vi.stubGlobal("fetch", fetched);
  vi.stubGlobal("navigator", {});
  vi.stubGlobal("window", { setTimeout: () => 0 });
  vi.stubGlobal("document", {
    createElement: () => {
      const link: FakeLink = {
        href: "",
        download: "",
        rel: "",
        clicked: false,
        click() {
          this.clicked = true;
        },
        remove() {},
      };
      links.push(link);
      return link;
    },
    body: { append: () => {} },
  });
  vi.stubGlobal("URL", { createObjectURL: () => "blob:made", revokeObjectURL: () => {} });
});

afterEach(() => vi.unstubAllGlobals());

const file = new File(["bytes"], "chart.png", { type: "image/png" });

describe("saveFile", () => {
  it("reads a server file into a blob link, which saves it cross-origin", async () => {
    await saveFile({ url: "http://h/a", name: "chart.png", share: false });
    expect(fetched.mock.calls[0][0]).toBe("http://h/a");
    expect(links[0]).toMatchObject({ href: "blob:made", download: "chart.png", clicked: true });
  });

  it("links a local file as it is", async () => {
    await saveFile({ url: "blob:local", name: "chart.png", share: false });
    expect(fetched).not.toHaveBeenCalled();
    expect(links[0].href).toBe("blob:local");
  });

  it("fails when the server has no file", async () => {
    fetched.mockImplementation(async () => new Response("", { status: 404 }));
    await expect(saveFile({ url: "http://h/a", name: "chart.png", share: false })).rejects.toThrow("404");
    expect(links).toHaveLength(0);
  });

  it("shares the bytes the page holds without reading them again", async () => {
    const sharing = share(async () => {});
    await saveFile({ url: "http://h/a", name: "chart.png", file, share: true });
    expect(sharing).toHaveBeenCalledWith({ files: [file] });
    expect(fetched).not.toHaveBeenCalled();
    expect(links).toHaveLength(0);
  });

  it("is silent when the share is cancelled", async () => {
    share(async () => {
      throw Object.assign(new Error("cancelled"), { name: "AbortError" });
    });
    await saveFile({ url: "http://h/a", name: "chart.png", file, share: true });
    expect(links).toHaveLength(0);
  });

  it("links the file when the share wants a fresh tap", async () => {
    share(async () => {
      throw Object.assign(new Error("no gesture"), { name: "NotAllowedError" });
    });
    await saveFile({ url: "http://h/a", name: "chart.png", file, share: true });
    expect(links[0]).toMatchObject({ href: "blob:made", download: "chart.png", clicked: true });
  });

  it("links the file when the sheet will not take it", async () => {
    const sharing = share(async () => {}, false);
    await saveFile({ url: "http://h/a", name: "chart.png", file, share: true });
    expect(sharing).not.toHaveBeenCalled();
    expect(links[0].clicked).toBe(true);
  });

  it("links the file on a browser without a share sheet", async () => {
    await saveFile({ url: "http://h/a", name: "chart.png", file, share: true });
    expect(links[0].clicked).toBe(true);
  });

  it("reads a local file for the share", async () => {
    const sharing = share(async () => {});
    await saveFile({ url: "blob:local", name: "chart.png", share: true });
    expect(fetched.mock.calls[0][0]).toBe("blob:local");
    const [data] = sharing.mock.calls[0] as unknown as [{ files: File[] }];
    expect(data.files[0]).toMatchObject({ name: "chart.png", type: "image/png" });
  });

  it("revokes the blob link only later", async () => {
    const later = vi.fn<(run: () => void) => number>();
    const revoke = vi.fn();
    vi.stubGlobal("window", { setTimeout: later });
    vi.stubGlobal("URL", { createObjectURL: () => "blob:made", revokeObjectURL: revoke });
    await saveFile({ url: "http://h/a", name: "chart.png", share: false });
    expect(revoke).not.toHaveBeenCalled();
    later.mock.calls[0][0]();
    expect(revoke).toHaveBeenCalledWith("blob:made");
  });
});
