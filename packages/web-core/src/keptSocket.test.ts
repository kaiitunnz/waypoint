import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { keepSocket, PAUSE_AFTER_MS, type SocketEvents } from "./keptSocket";

function setup({ pauses = true, hidden = false } = {}) {
  const sockets: { events: SocketEvents; closed: boolean }[] = [];
  const onOpen = vi.fn();
  const onDown = vi.fn();
  const page = Object.assign(new EventTarget(), { visibilityState: (hidden ? "hidden" : "visible") as DocumentVisibilityState });
  const network = new EventTarget();
  const kept = keepSocket(
    (events) => {
      const socket = { events, closed: false };
      sockets.push(socket);
      return { close: () => void (socket.closed = true) };
    },
    { onOpen, onDown, pausesWhenHidden: () => pauses, page, network },
  );
  const show = (state: DocumentVisibilityState) => {
    page.visibilityState = state;
    page.dispatchEvent(new Event("visibilitychange"));
  };
  const last = () => sockets[sockets.length - 1];
  return { sockets, last, onOpen, onDown, show, page, network, kept };
}

describe("keepSocket", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("reconnects with backoff, and starts the backoff over once open", () => {
    const { sockets, last, onDown } = setup();
    for (const delay of [500, 1000, 2000]) {
      last().events.onClose();
      vi.advanceTimersByTime(delay - 1);
      const before = sockets.length;
      vi.advanceTimersByTime(1);
      expect(sockets.length).toBe(before + 1);
    }
    expect(onDown).toHaveBeenCalledTimes(3);
    last().events.onOpen();
    last().events.onClose();
    vi.advanceTimersByTime(500);
    expect(sockets.length).toBe(5);
  });

  it("lets the socket go after a while hidden, says nothing is down, and reopens on return", () => {
    const { sockets, last, onDown, onOpen, show } = setup();
    last().events.onOpen();
    show("hidden");
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    expect(last().closed).toBe(true);
    // The close of a socket let go arrives late.
    last().events.onClose();
    vi.advanceTimersByTime(60_000);
    expect(sockets.length).toBe(1);
    expect(onDown).not.toHaveBeenCalled();

    show("visible");
    expect(sockets.length).toBe(2);
    last().events.onOpen();
    expect(onOpen).toHaveBeenCalledTimes(2);
  });

  it("keeps the socket through a short look away", () => {
    const { sockets, last, show } = setup();
    last().events.onOpen();
    show("hidden");
    vi.advanceTimersByTime(PAUSE_AFTER_MS - 1);
    show("visible");
    vi.advanceTimersByTime(60_000);
    expect(sockets.length).toBe(1);
    expect(last().closed).toBe(false);
  });

  it("replaces a socket that slept through the pause with its page", () => {
    const { sockets, last, show } = setup();
    last().events.onOpen();
    show("hidden");
    // The page is suspended: time passes and no timer runs.
    vi.setSystemTime(Date.now() + 3_600_000);
    show("visible");
    expect(sockets.length).toBe(2);
    expect(sockets[0].closed).toBe(true);
  });

  it("keeps the socket of a page that never pauses, and reconnects at once on its return", () => {
    const { sockets, last, show } = setup({ pauses: false });
    last().events.onOpen();
    show("hidden");
    vi.advanceTimersByTime(3_600_000);
    expect(last().closed).toBe(false);
    for (let i = 0; i < 6; i += 1) {
      last().events.onClose();
      vi.advanceTimersByTime(15_000);
    }
    last().events.onClose();
    const before = sockets.length;
    show("visible");
    expect(sockets.length).toBe(before + 1);
  });

  it("reconnects at once when the network returns, unless paused", () => {
    const { sockets, last, show, network } = setup();
    last().events.onClose();
    network.dispatchEvent(new Event("online"));
    expect(sockets.length).toBe(2);

    show("hidden");
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    network.dispatchEvent(new Event("online"));
    expect(sockets.length).toBe(2);
  });

  it("tries again at once when asked, only while a try is waiting", () => {
    const { sockets, last, kept } = setup();
    kept.retry();
    expect(sockets.length).toBe(1);
    last().events.onClose();
    kept.retry();
    expect(sockets.length).toBe(2);
    vi.advanceTimersByTime(60_000);
    expect(sockets.length).toBe(2);
  });

  it("pauses a page that starts hidden", () => {
    const { last } = setup({ hidden: true });
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    expect(last().closed).toBe(true);
  });

  it("closes for good", () => {
    const { sockets, last, kept, show, network } = setup();
    last().events.onClose();
    kept.close();
    vi.advanceTimersByTime(60_000);
    network.dispatchEvent(new Event("online"));
    show("hidden");
    show("visible");
    expect(sockets.length).toBe(1);
  });
});
