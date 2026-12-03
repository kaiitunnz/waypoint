export interface DiffStat {
  additions: number;
  deletions: number;
}

// One Changes row's diff: the staged slice (index against HEAD) or the working tree against HEAD. The
// status signature changes when the file's state does (a file staged since reads differently).
export interface DiffStatRef {
  path: string;
  staged: boolean;
  signature: string;
}

export function diffStatKey({ path, staged, signature }: DiffStatRef): string {
  return `${staged ? "s" : "w"}\u0000${signature}\u0000${path}`;
}

// The git status columns of a changed file, which tell when its diff is a different one.
export function statusSignature(file: { indexStatus: string; worktreeStatus: string; untracked: boolean; oldPath: string | null }): string {
  return `${file.untracked ? "?" : file.indexStatus}${file.worktreeStatus}${file.oldPath ?? ""}`;
}

export interface DiffStatsLoader {
  // The counts known for a row; undefined before they have been read, null where the diff has none to give.
  get: (ref: DiffStatRef) => DiffStat | null | undefined;
  // Reads a row's counts unless known and current; rows wait their turn behind at most `concurrency` reads.
  request: (ref: DiffStatRef) => void;
  // A row left the screen before its read began: it is dropped from the queue.
  release: (ref: DiffStatRef) => void;
  // Counts learnt elsewhere (the preview read the same diff) are taken as read.
  record: (ref: DiffStatRef, stat: DiffStat) => void;
  // Everything known is out of date: counts stay on screen until their rows are read again.
  invalidate: () => void;
  subscribe: (listener: () => void) => () => void;
  // Increases whenever `get` may answer differently.
  version: () => number;
}

interface Entry {
  stat: DiffStat | null;
  generation: number;
}

// Fetches Changes-row counts a few at a time. The status endpoint has no counts, so each comes from the
// file's own diff, read only for rows in view.
export function createDiffStatsLoader(read: (ref: DiffStatRef) => Promise<DiffStat | null>, concurrency = 3): DiffStatsLoader {
  const entries = new Map<string, Entry>();
  const queued = new Map<string, DiffStatRef>();
  const running = new Set<string>();
  // Rows asked about and not released since: those a stale answer is read again for.
  const wanted = new Set<string>();
  const listeners = new Set<() => void>();
  let generation = 0;
  let version = 0;

  const changed = () => {
    version += 1;
    for (const listener of listeners) listener();
  };

  const pump = () => {
    while (running.size < concurrency && queued.size > 0) {
      const [key, ref] = queued.entries().next().value as [string, DiffStatRef];
      queued.delete(key);
      running.add(key);
      const started = generation;
      read(ref)
        .catch(() => null)
        .then((stat) => {
          running.delete(key);
          // An answer from before an invalidation still shows, but its row is asked again if still wanted.
          entries.set(key, { stat, generation: started });
          if (started !== generation && wanted.has(key)) queued.set(key, ref);
          changed();
          pump();
        });
    }
  };

  return {
    get: (ref) => entries.get(diffStatKey(ref))?.stat,
    request: (ref) => {
      const key = diffStatKey(ref);
      wanted.add(key);
      if (queued.has(key) || running.has(key)) return;
      const known = entries.get(key);
      if (known && known.generation === generation) return;
      queued.set(key, ref);
      pump();
    },
    release: (ref) => {
      const key = diffStatKey(ref);
      wanted.delete(key);
      queued.delete(key);
    },
    record: (ref, stat) => {
      const key = diffStatKey(ref);
      queued.delete(key);
      entries.set(key, { stat, generation });
      changed();
    },
    invalidate: () => {
      generation += 1;
      queued.clear();
      changed();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    version: () => version,
  };
}
