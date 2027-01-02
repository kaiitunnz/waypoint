type ReadableStorage = Pick<Storage, "getItem">;
type WritableStorage = Pick<Storage, "removeItem" | "setItem">;

// A key's stored string; null where there is none or storage cannot be read.
export function readItem(storage: ReadableStorage | null, key: string): string | null {
  try {
    return storage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

// Stores `value`, or removes the key for null. Says whether storage took it; storage can be
// unavailable (private windows, a full quota).
export function writeItem(storage: WritableStorage | null, key: string, value: string | null): boolean {
  if (!storage) return false;
  try {
    if (value === null) storage.removeItem(key);
    else storage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}

// Only a choice that differs from `fallback` is stored, so a stored "0" always means off and "1" on.
export function readStoredFlag(storage: ReadableStorage | null, key: string, fallback: boolean): boolean {
  const stored = readItem(storage, key);
  if (stored === "0") return false;
  if (stored === "1") return true;
  return fallback;
}

export function writeStoredFlag(storage: WritableStorage | null, key: string, value: boolean, fallback: boolean): boolean {
  const stored = value ? "1" : "0";
  return writeItem(storage, key, value === fallback ? null : stored);
}

export interface StoredValue<T> {
  get: () => T;
  set: (value: T) => void;
  subscribe: (listener: () => void) => () => void;
}

// Readers of a key in this tab learn of a change through these; other tabs through `storage`.
const sameTab = new Map<string, Set<() => void>>();
// Choices storage refused, kept for the life of the page.
const unsaved = new Map<string, unknown>();

// Reading the property itself can throw where storage is blocked.
const webStorage = (area: "localStorage" | "sessionStorage") => (): Storage | null => {
  try {
    return typeof window === "undefined" ? null : window[area];
  } catch {
    return null;
  }
};

export const browserStorage = webStorage("localStorage");
// Storage of this window alone: it survives a reload, and a new window starts empty.
export const windowStorage = webStorage("sessionStorage");

// `write` says whether storage took the value.
function storedValue<T>(key: string, read: () => T, write: (value: T) => boolean): StoredValue<T> {
  return {
    get: () => (unsaved.get(key) as T | undefined) ?? read(),
    set: (value) => {
      if (write(value)) unsaved.delete(key);
      else unsaved.set(key, value);
      for (const listener of sameTab.get(key) ?? []) listener();
    },
    subscribe: (listener) => {
      const listeners = sameTab.get(key) ?? new Set();
      sameTab.set(key, listeners.add(listener));
      const onStorage = (event: StorageEvent) => {
        if (event.key === key || event.key === null) listener();
      };
      if (typeof window !== "undefined") window.addEventListener("storage", onStorage);
      return () => {
        listeners.delete(listener);
        if (typeof window !== "undefined") window.removeEventListener("storage", onStorage);
      };
    },
  };
}

// A flag remembered in this browser, or in the `storage` given, `fallback` until a
// choice is made. Every reader of one key agrees wherever they share that storage.
export function storedFlag(key: string, fallback: boolean, storage: () => Storage | null = browserStorage): StoredValue<boolean> {
  return storedValue(
    key,
    () => readStoredFlag(storage(), key, fallback),
    (value) => writeStoredFlag(storage(), key, value, fallback),
  );
}

// One of `allowed`, remembered as a flag is. A stored value that is not allowed reads as `fallback`.
export function storedChoice<T extends string>(
  key: string,
  allowed: readonly T[],
  fallback: T,
  storage: () => Storage | null = browserStorage,
): StoredValue<T> {
  return storedValue(
    key,
    () => {
      const stored = readItem(storage(), key);
      return allowed.find((choice) => choice === stored) ?? fallback;
    },
    (value) => writeItem(storage(), key, value === fallback ? null : value),
  );
}
