// Compare a server timestamp with serverNow(), never Date.now(): the two clocks can
// disagree.

// A `Date` header drops the milliseconds and uvicorn rewrites it once a second, so the
// server's clock reads up to this much later than the header says.
const DATE_LAG_MS = 2_000;
// A slower answer says too little about the clocks to replace the offset held.
const MAX_ROUND_TRIP_MS = 5_000;

// What is known of one server's clock.
interface Clock {
  // The server's clock minus this client's, in ms.
  offset: number;
  // What the headers read from the host so far allow the offset to be.
  bounds: { least: number; most: number } | null;
}

const clocks = new Map<string, Clock>();
// The host synced last, and the host an app that keeps several servers has on screen.
let latest = "";
let selected: string | null = null;
const listeners = new Set<() => void>();
const inFlight = new Map<string, Promise<void>>();

// The server's clock minus this client's, in ms: of `host`, else of the server on screen.
export function serverClockOffset(host?: string | null): number {
  return clocks.get(host ?? selected ?? latest)?.offset ?? 0;
}

// A time on this client's clock, on the server's.
export function toServerTime(clientMs: number, host?: string | null): number {
  return clientMs + serverClockOffset(host);
}

// A time a server gave, on this client's clock, so times of several servers compare.
export function toClientTime(serverMs: number, host: string): number {
  return serverMs - serverClockOffset(host);
}

export function serverNow(host?: string | null): number {
  return toServerTime(Date.now(), host);
}

export function subscribeServerClock(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function clockOf(host: string): Clock {
  let clock = clocks.get(host);
  if (!clock) {
    clock = { offset: 0, bounds: null };
    clocks.set(host, clock);
  }
  return clock;
}

// Makes a change and tells the listeners where it moved an offset they may read.
function changing(change: () => void): void {
  const read = () => [serverClockOffset(), ...[...clocks.values()].map((clock) => clock.offset)];
  const before = read();
  change();
  const after = read();
  if (before[0] === after[0] && after.slice(1).every((offset, index) => offset === (before[index + 1] ?? 0))) return;
  for (const listener of listeners) listener();
}

// Keeps `serverNow` to one server, whichever is synced later; null follows the last synced.
export function selectServerClock(host: string | null): void {
  changing(() => {
    selected = host;
  });
}

// Takes in the `Date` header of a request sent and answered at these client times, and
// gives the offset the headers so far show.
function readDate(clock: Clock, date: string | null, sentAt: number, receivedAt: number): number {
  const header = date ? Date.parse(date) : Number.NaN;
  // A server that does not expose its `Date` is taken to agree.
  if (!Number.isFinite(header)) return 0;
  let least = header - receivedAt;
  let most = header + DATE_LAG_MS - sentAt;
  // Headers narrow one another while they overlap; one that does not means a clock moved.
  if (clock.bounds && least <= clock.bounds.most && most >= clock.bounds.least) {
    least = Math.max(least, clock.bounds.least);
    most = Math.min(most, clock.bounds.most);
  }
  clock.bounds = { least, most };
  if (least <= 0 && most >= 0) return 0;
  // The latest the server can be, so a time it has just written never reads as the future.
  return most;
}

async function measure(host: string): Promise<void> {
  const sentAt = Date.now();
  let date: string | null;
  try {
    const response = await fetch(`${host}/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(MAX_ROUND_TRIP_MS),
    });
    date = response.headers.get("date");
  } catch {
    return;
  }
  const receivedAt = Date.now();
  // A suspended page's timer can let an answer through long after the timeout.
  if (receivedAt - sentAt > MAX_ROUND_TRIP_MS) return;
  changing(() => {
    const clock = clockOf(host);
    clock.offset = readDate(clock, date, sentAt, receivedAt);
  });
}

export function syncServerClock(host: string): Promise<void> {
  changing(() => {
    latest = host;
  });
  const running = inFlight.get(host);
  if (running) return running;
  const next = measure(host).finally(() => inFlight.delete(host));
  inFlight.set(host, next);
  return next;
}
