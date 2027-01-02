// A socket a page keeps open: reconnected with backoff, at once when the page or the network
// returns, and, where asked, let go while the page has been hidden for a while.

// How long a page stays hidden before its socket is let go.
export const PAUSE_AFTER_MS = 10_000;

const RECONNECT_MIN_MS = 500;
const RECONNECT_MAX_MS = 15_000;

export interface SocketEvents {
  onOpen: () => void;
  onClose: () => void;
}

type Page = Pick<Document, "visibilityState" | "addEventListener" | "removeEventListener">;
type Network = Pick<Window, "addEventListener" | "removeEventListener">;

export interface KeptSocketOptions {
  onOpen: () => void;
  // The socket closed and is to be tried again. A socket let go while hidden is not down.
  onDown: () => void;
  // Asked each time the page hides.
  pausesWhenHidden?: () => boolean;
  page?: Page;
  network?: Network;
}

export interface KeptSocket {
  // Closes the socket for good.
  close: () => void;
  // Tries again now, where a try is waiting.
  retry: () => void;
}

export function keepSocket(
  open: (events: SocketEvents) => { close: () => void },
  { onOpen, onDown, pausesWhenHidden = () => false, page = document, network = window }: KeptSocketOptions,
): KeptSocket {
  let socket: { close: () => void } | null = null;
  // Tells the socket in use from one let go, whose events are late.
  let current = 0;
  let attempt = 0;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let pause: ReturnType<typeof setTimeout> | null = null;
  let hiddenAt: number | null = null;
  let paused = false;

  function drop(): void {
    current += 1;
    if (retryTimer !== null) clearTimeout(retryTimer);
    retryTimer = null;
    socket?.close();
    socket = null;
  }

  function connect(): void {
    drop();
    const mine = current;
    socket = open({
      onOpen: () => {
        if (mine !== current) return;
        attempt = 0;
        onOpen();
      },
      onClose: () => {
        if (mine !== current) return;
        socket = null;
        retryTimer = setTimeout(connect, Math.min(RECONNECT_MAX_MS, RECONNECT_MIN_MS * 2 ** attempt));
        attempt += 1;
        onDown();
      },
    });
  }

  function reconnectNow(): void {
    attempt = 0;
    connect();
  }

  function onVisibility(): void {
    if (page.visibilityState === "hidden") {
      if (hiddenAt !== null || !pausesWhenHidden()) return;
      hiddenAt = Date.now();
      pause = setTimeout(() => {
        // A suspended page runs this once it is shown again.
        if (page.visibilityState !== "hidden") return;
        paused = true;
        drop();
      }, PAUSE_AFTER_MS);
      return;
    }
    // A socket left open through a long sleep can be dead with no close to say so.
    const slept = hiddenAt !== null && Date.now() - hiddenAt >= PAUSE_AFTER_MS;
    if (pause !== null) clearTimeout(pause);
    pause = null;
    hiddenAt = null;
    if (paused || slept || retryTimer !== null) {
      paused = false;
      reconnectNow();
    }
  }

  function retry(): void {
    if (!paused && retryTimer !== null) reconnectNow();
  }

  page.addEventListener("visibilitychange", onVisibility);
  network.addEventListener("online", retry);
  connect();
  if (page.visibilityState === "hidden") onVisibility();

  const close = () => {
    page.removeEventListener("visibilitychange", onVisibility);
    network.removeEventListener("online", retry);
    if (pause !== null) clearTimeout(pause);
    drop();
  };
  return { close, retry };
}
