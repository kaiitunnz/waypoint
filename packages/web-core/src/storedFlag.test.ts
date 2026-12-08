import { afterEach, describe, expect, it, vi } from "vitest";

import { readStoredFlag, storedChoice, storedFlag, windowStorage, writeStoredFlag } from "./storedFlag";

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
    removeItem: (key: string) => void data.delete(key),
    data,
  };
}

const broken = {
  getItem: () => {
    throw new Error("denied");
  },
  setItem: () => {
    throw new Error("denied");
  },
  removeItem: () => {
    throw new Error("denied");
  },
};

describe("readStoredFlag and writeStoredFlag", () => {
  it("stores only a choice that differs from the fallback", () => {
    for (const fallback of [true, false]) {
      const storage = memoryStorage();
      expect(readStoredFlag(storage, "k", fallback)).toBe(fallback);
      expect(writeStoredFlag(storage, "k", !fallback, fallback)).toBe(true);
      expect(storage.data.get("k")).toBe(fallback ? "0" : "1");
      expect(readStoredFlag(storage, "k", fallback)).toBe(!fallback);
      expect(writeStoredFlag(storage, "k", fallback, fallback)).toBe(true);
      expect(storage.data.has("k")).toBe(false);
    }
  });

  it("lets a stored choice win over either fallback", () => {
    const storage = memoryStorage();
    storage.setItem("k", "0");
    expect(readStoredFlag(storage, "k", true)).toBe(false);
    storage.setItem("k", "1");
    expect(readStoredFlag(storage, "k", false)).toBe(true);
  });

  it("keeps each key apart", () => {
    const storage = memoryStorage();
    writeStoredFlag(storage, "a", false, true);
    expect(readStoredFlag(storage, "b", true)).toBe(true);
  });

  it("falls back when storage is missing or throws", () => {
    for (const fallback of [true, false]) {
      expect(readStoredFlag(null, "k", fallback)).toBe(fallback);
      expect(readStoredFlag(broken, "k", fallback)).toBe(fallback);
      expect(writeStoredFlag(broken, "k", !fallback, fallback)).toBe(false);
      expect(writeStoredFlag(null, "k", !fallback, fallback)).toBe(false);
    }
  });
});

describe("storedFlag", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reads its default, then the stored choice", () => {
    const storage = memoryStorage();
    const flag = storedFlag("a", true, () => storage as unknown as Storage);
    expect(flag.get()).toBe(true);
    flag.set(false);
    expect(flag.get()).toBe(false);
    expect(storage.data.get("a")).toBe("0");
  });

  it("tells every reader of the key in this tab, and no other key", () => {
    const storage = () => memoryStorage() as unknown as Storage;
    const shared = memoryStorage();
    const one = storedFlag("b", true, () => shared as unknown as Storage);
    const two = storedFlag("b", true, () => shared as unknown as Storage);
    const other = storedFlag("c", true, storage);
    const heard = vi.fn();
    const unrelated = vi.fn();
    const stop = two.subscribe(heard);
    other.subscribe(unrelated);
    one.set(false);
    expect(heard).toHaveBeenCalledTimes(1);
    expect(two.get()).toBe(false);
    expect(unrelated).not.toHaveBeenCalled();
    stop();
    one.set(true);
    expect(heard).toHaveBeenCalledTimes(1);
  });

  it("keeps a choice storage refuses for the life of the page", () => {
    const refusing = { getItem: () => null, setItem: () => { throw new Error("full"); }, removeItem: () => {} };
    const flag = storedFlag("d", true, () => refusing as unknown as Storage);
    flag.set(false);
    expect(flag.get()).toBe(false);
  });

  it("drops a refused choice once storage takes a later one, so other tabs are heard again", () => {
    const storage = memoryStorage();
    let refuse = true;
    const flaky = {
      getItem: (key: string) => storage.getItem(key),
      setItem: (key: string, value: string) => {
        if (refuse) throw new Error("full");
        storage.setItem(key, value);
      },
      removeItem: (key: string) => storage.removeItem(key),
    };
    const flag = storedFlag("g", true, () => flaky as unknown as Storage);
    flag.set(false);
    expect(storage.data.has("g")).toBe(false);
    expect(flag.get()).toBe(false);
    refuse = false;
    flag.set(false);
    storage.setItem("g", "1");
    expect(flag.get()).toBe(true);
  });

  it("keeps a window's choice in its session storage alone", () => {
    const sessionStorage = memoryStorage();
    const localStorage = memoryStorage();
    localStorage.setItem("w", "1");
    vi.stubGlobal("window", { sessionStorage, localStorage });
    const flag = storedFlag("w", false, windowStorage);
    // A choice in browser-wide storage is not this window's.
    expect(flag.get()).toBe(false);
    flag.set(true);
    expect(sessionStorage.data.get("w")).toBe("1");
    flag.set(false);
    expect(sessionStorage.data.has("w")).toBe(false);
    expect(localStorage.data.get("w")).toBe("1");
  });

  it("hears a change made in another tab", () => {
    const target = new EventTarget();
    vi.stubGlobal("window", target);
    const heard = vi.fn();
    storedFlag("e", true, () => null).subscribe(heard);
    target.dispatchEvent(Object.assign(new Event("storage"), { key: "f" }));
    expect(heard).not.toHaveBeenCalled();
    target.dispatchEvent(Object.assign(new Event("storage"), { key: "e" }));
    expect(heard).toHaveBeenCalledTimes(1);
  });
});

describe("storedChoice", () => {
  const SIZES = ["small", "medium", "large"] as const;

  it("reads its default, stores only another choice, and tells readers of the key", () => {
    const storage = memoryStorage();
    const target = () => storage as unknown as Storage;
    const choice = storedChoice("size", SIZES, "medium", target);
    const heard = vi.fn();
    storedChoice("size", SIZES, "medium", target).subscribe(heard);
    expect(choice.get()).toBe("medium");
    choice.set("large");
    expect(choice.get()).toBe("large");
    expect(storage.data.get("size")).toBe("large");
    choice.set("medium");
    expect(storage.data.has("size")).toBe(false);
    expect(heard).toHaveBeenCalledTimes(2);
  });

  it("reads a value that is not allowed, or unreadable storage, as the default", () => {
    const storage = memoryStorage();
    storage.setItem("size2", "huge");
    expect(storedChoice("size2", SIZES, "small", () => storage as unknown as Storage).get()).toBe("small");
    expect(storedChoice("size3", SIZES, "small", () => null).get()).toBe("small");
    expect(storedChoice("size3", SIZES, "small", () => broken as unknown as Storage).get()).toBe("small");
  });

  it("keeps a choice storage refuses for the life of the page", () => {
    const choice = storedChoice("size4", SIZES, "small", () => null);
    choice.set("large");
    expect(choice.get()).toBe("large");
  });
});
