import type { WorkspaceTreeEntry } from "../api";

// What the tree knows of one folder: the entries loaded so far, how many the server holds beyond
// them, and whether a request for it is out or has failed.
export interface DirState {
  entries: WorkspaceTreeEntry[];
  overflow: number | null;
  loading: boolean;
  error: string | null;
}

export interface TreeState {
  // By folder path; "" is the workspace root.
  dirs: ReadonlyMap<string, DirState>;
  expanded: ReadonlySet<string>;
}

export interface TreePage {
  entries: WorkspaceTreeEntry[];
  overflow: number | null;
}

// The most entries one request can ask for.
export const TREE_PAGE_MAX = 2000;
export const TREE_PAGE_DEFAULT = 500;

export function initialTreeState(): TreeState {
  return { dirs: new Map(), expanded: new Set([""]) };
}

// Folders first, then by name; the server's own order is by lowercase name.
export function sortEntries(entries: readonly WorkspaceTreeEntry[]): WorkspaceTreeEntry[] {
  return [...entries].sort((a, b) => {
    if (a.kind === "dir" && b.kind !== "dir") return -1;
    if (a.kind !== "dir" && b.kind === "dir") return 1;
    return a.name.localeCompare(b.name);
  });
}

// The next page appended to a folder's entries: a name already listed (a refresh can land
// mid-request) is kept once, and the whole is sorted again.
export function mergePage(existing: readonly WorkspaceTreeEntry[], page: readonly WorkspaceTreeEntry[]): WorkspaceTreeEntry[] {
  const byName = new Map<string, WorkspaceTreeEntry>();
  for (const entry of [...existing, ...page]) {
    if (!byName.has(entry.name)) byName.set(entry.name, entry);
  }
  return sortEntries([...byName.values()]);
}

// How many entries a refresh asks of a folder: enough to cover the pages loaded with "Show more",
// within what the server allows (a folder paged past the cap falls back to it). Undefined asks
// for the default page.
export function refreshLimit(loaded: number): number | undefined {
  return loaded > 0 ? Math.min(TREE_PAGE_MAX, Math.max(TREE_PAGE_DEFAULT, loaded)) : undefined;
}

export function joinPath(parent: string, name: string): string {
  return parent ? `${parent}/${name}` : name;
}

// "a/b/c" is in "a/b"; a top-level entry is in the root, "".
export function parentDir(path: string): string {
  const slash = path.lastIndexOf("/");
  return slash >= 0 ? path.slice(0, slash) : "";
}

// Every folder on the way to a path, the path itself last: "a/b/c" gives "a", "a/b", "a/b/c".
export function ancestorDirs(path: string): string[] {
  const chain: string[] = [];
  let at = "";
  for (const part of path.split("/").filter(Boolean)) {
    at = joinPath(at, part);
    chain.push(at);
  }
  return chain;
}

export type TreeAction =
  // A new session or host: nothing is known.
  | { type: "reset" }
  // A folder is being (re)loaded; what it already lists stays until the answer.
  | { type: "load-start"; dir: string }
  | { type: "load-ok"; dir: string; page: TreePage }
  | { type: "load-fail"; dir: string; error: string }
  // The next page of a capped folder; ignored while the folder is loading.
  | { type: "more-start"; dir: string }
  | { type: "more-ok"; dir: string; page: TreePage }
  | { type: "more-fail"; dir: string; error: string }
  | { type: "toggle"; dir: string }
  | { type: "expand"; dirs: readonly string[] };

function withDir(state: TreeState, dir: string, next: DirState): TreeState {
  const dirs = new Map(state.dirs);
  dirs.set(dir, next);
  return { ...state, dirs };
}

export function treeReducer(state: TreeState, action: TreeAction): TreeState {
  switch (action.type) {
    case "reset":
      return initialTreeState();
    case "load-start": {
      const existing = state.dirs.get(action.dir);
      return withDir(state, action.dir, {
        entries: existing?.entries ?? [],
        overflow: existing?.overflow ?? null,
        loading: true,
        error: null,
      });
    }
    case "load-ok":
      return withDir(state, action.dir, {
        entries: sortEntries(action.page.entries),
        overflow: action.page.overflow,
        loading: false,
        error: null,
      });
    case "load-fail":
      return withDir(state, action.dir, { entries: [], overflow: null, loading: false, error: action.error });
    case "more-start": {
      const existing = state.dirs.get(action.dir);
      if (!existing || existing.loading) return state;
      return withDir(state, action.dir, { ...existing, loading: true, error: null });
    }
    case "more-ok": {
      const existing = state.dirs.get(action.dir);
      return withDir(state, action.dir, {
        entries: mergePage(existing?.entries ?? [], action.page.entries),
        overflow: action.page.overflow,
        loading: false,
        error: null,
      });
    }
    case "more-fail": {
      const existing = state.dirs.get(action.dir);
      return existing ? withDir(state, action.dir, { ...existing, loading: false, error: action.error }) : state;
    }
    case "toggle": {
      const expanded = new Set(state.expanded);
      if (expanded.has(action.dir)) expanded.delete(action.dir);
      else expanded.add(action.dir);
      return { ...state, expanded };
    }
    case "expand": {
      const expanded = new Set(state.expanded);
      for (const dir of action.dirs) expanded.add(dir);
      return { ...state, expanded };
    }
  }
}
