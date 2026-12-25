import { describe, expect, it } from "vitest";

import { MemoryStorage } from "../test-helpers";
import { createDraftStore } from "./draftStore";
import { keepReturnedInput, offerReturnedInput, openComposer } from "./returnedInput";

const HOST = "http://127.0.0.1:8797";

function stored() {
  const storage = new MemoryStorage();
  return createDraftStore({ storage: () => storage, idle: () => {} });
}

describe("returned input", () => {
  it("goes to the open composer and not to storage", () => {
    const store = stored();
    let field = "";
    const close = openComposer(HOST, "s1", (update) => (field = update(field)));
    offerReturnedInput(HOST, "s1", "the message", store);
    close();
    expect(field).toBe("the message");
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("never replaces what an open composer holds", () => {
    let field = "mine";
    const close = openComposer(HOST, "s1", (update) => (field = update(field)));
    offerReturnedInput(HOST, "s1", "the message", stored());
    close();
    expect(field).toBe("mine");
  });

  it("is stored for the composer that next opens, as returned text", () => {
    const store = stored();
    offerReturnedInput(HOST, "s1", "the message", store);
    expect(store.read(HOST, "s1")).toBe("the message");
    expect(store.readReturned(HOST, "s1")).toBe("the message");
  });

  it("never replaces a stored draft", () => {
    const store = stored();
    store.write(HOST, "s1", "mine");
    offerReturnedInput(HOST, "s1", "the message", store);
    expect(store.read(HOST, "s1")).toBe("mine");
    expect(store.readReturned(HOST, "s1")).toBe("");
  });

  it("leaves a stored draft alone when a returned copy is cleared", () => {
    const store = stored();
    store.write(HOST, "s1", "mine");
    store.clearReturned(HOST, "s1");
    expect(store.read(HOST, "s1")).toBe("mine");
    store.write(HOST, "s1", "");
    offerReturnedInput(HOST, "s1", "the message", store);
    store.clearReturned(HOST, "s1");
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("keeps nothing for an answer that handed nothing back", async () => {
    const taken: string[] = [];
    const close = openComposer(HOST, "s1", (update) => taken.push(update("")));
    await keepReturnedInput(HOST, "s1", Promise.resolve(null));
    await keepReturnedInput(HOST, "s1", Promise.resolve("back"));
    close();
    expect(taken).toEqual(["back"]);
  });
});
