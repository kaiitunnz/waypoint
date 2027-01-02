import { afterEach, describe, expect, it } from "vitest";

import { MemoryStorage } from "../test-helpers";
import { createDraftStore } from "./draftStore";
import { fileByServer, refileText, storageScope, type FiledServer } from "./storageScope";
import { createUnsentStore, type UnsentMessage } from "./unsentStore";

const A = "http://100.101.12.7:8787";
const MOVED = "https://build-box.tailnet.ts.net:8787";

const filed = (ref: string, urls: string[] = [A], key = "k1"): FiledServer => ({ key, ref, urls });

const message = (id: string, at: number): UnsentMessage => ({
  id,
  text: id,
  shell: false,
  at,
  afterId: null,
  afterSequence: null,
  files: 0,
});

function device() {
  const storage = new MemoryStorage();
  let time = 1_000;
  const clock = { now: () => (time += 1) };
  const drafts = () => createDraftStore({ storage: () => storage, now: clock.now, idle: () => {} });
  const unsent = () => createUnsentStore({ storage: () => storage, now: clock.now, idle: () => {} });
  // A message whose request ended without an answer.
  const leave = (host: string, sessionId: string, left: UnsentMessage) => {
    const store = unsent();
    store.begin(host, sessionId, left);
    store.keep(host, sessionId, left.id);
  };
  const file = (...servers: FiledServer[]) => fileByServer(servers, () => storage);
  const keys = () => Array.from({ length: storage.length }, (_, index) => storage.key(index) ?? "").sort();
  return { storage, drafts, unsent, leave, file, keys };
}

// The registry is the module's own.
afterEach(() => fileByServer([], () => null));

describe("filing stored text by server", () => {
  it("names a server's text by the server, whatever its address", () => {
    const { drafts, file, keys } = device();
    file(filed("id-a", [A]));

    drafts().write(A, "s", "half written");

    expect(keys()).toEqual(["waypoint.draft/id-a/s"]);
    file(filed("id-a", [MOVED]));
    expect(storageScope(MOVED)).toBe("id-a");
    expect(drafts().read(MOVED, "s")).toBe("half written");
  });

  it("leaves an address no server has as its own name", () => {
    const { drafts, file, keys } = device();
    file(filed("id-a", [A]));

    drafts().write("http://other:1", "s", "x");

    expect(keys()).toEqual([`waypoint.draft/${encodeURIComponent("http://other:1")}/s`]);
  });

  it("moves what an earlier build kept under the address, once", () => {
    const { drafts, unsent, leave, file, keys } = device();
    drafts().write(A, "s", "kept draft");
    leave(A, "s", message("m1", 10));

    file(filed("id-a"));

    expect(keys()).toEqual(["waypoint.draft/id-a/s", "waypoint.unsent/id-a/s"]);
    expect(drafts().read(A, "s")).toBe("kept draft");
    expect(unsent().list(A, "s").map((entry) => entry.id)).toEqual(["m1"]);
    file(filed("id-a"));
    expect(drafts().read(A, "s")).toBe("kept draft");
  });

  it("moves text filed under the device's key once the server has said its id", () => {
    const { drafts, file, keys } = device();
    file(filed("k1"));
    drafts().write(A, "s", "typed before the update");
    expect(keys()).toEqual(["waypoint.draft/k1/s"]);

    file(filed("id-a"));

    expect(keys()).toEqual(["waypoint.draft/id-a/s"]);
  });

  it("does not put an older draft over a newer one", () => {
    const { drafts, file } = device();
    drafts().write(A, "s", "older, under the old address");
    // The server is known by a new address first, and by the old one after.
    file(filed("id-a", [MOVED]));
    drafts().write(MOVED, "s", "newer");

    file(filed("id-a", [A, MOVED]));

    expect(drafts().read(MOVED, "s")).toBe("newer");
  });

  it("keeps the newer of two drafts", () => {
    const { drafts, file } = device();
    drafts().write(A, "s", "older");
    file(filed("id-a"));
    // Written under the address again, as by a build that keeps them there.
    fileByServer([], () => null);
    drafts().write(A, "s", "newer");

    file(filed("id-a"));

    expect(drafts().read(A, "s")).toBe("newer");
  });

  it("joins the unsent messages of both names, each once, in the order sent", () => {
    const { unsent, leave, file } = device();
    leave(A, "s", message("m2", 20));
    leave(A, "s", message("m3", 30));
    file(filed("id-a"));
    fileByServer([], () => null);
    leave(A, "s", message("m1", 10));
    leave(A, "s", message("m2", 20));

    file(filed("id-a"));

    expect(unsent().list(A, "s").map((entry) => entry.id)).toEqual(["m1", "m2", "m3"]);
  });

  it("keeps text where it is when it cannot be written under the new name", () => {
    const { storage, drafts, file, keys } = device();
    drafts().write(A, "s", "precious");
    const full = storage.setItem.bind(storage);
    storage.setItem = () => {
      throw new Error("quota");
    };

    file(filed("id-a"));

    storage.setItem = full;
    expect(keys()).toEqual([`waypoint.draft/${encodeURIComponent(A)}/s`]);
  });

  it("files the text of a tab left on an older address", () => {
    const { drafts, file } = device();
    drafts().write(A, "s", "typed at the old address");

    file(filed("id-a", [MOVED, A]));

    expect(drafts().read(MOVED, "s")).toBe("typed at the old address");
  });
});

describe("handing text on", () => {
  it("moves everything under one name to another", () => {
    const { drafts, file, keys, storage } = device();
    file(filed("k1"));
    drafts().write(A, "s", "half written");

    refileText("k1", A, () => storage);

    expect(keys()).toEqual([`waypoint.draft/${encodeURIComponent(A)}/s`]);
    file(filed("k2", [A], "k2"));
    expect(drafts().read(A, "s")).toBe("half written");
  });
});
