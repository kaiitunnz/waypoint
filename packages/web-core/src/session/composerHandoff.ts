// What a message box leaves for the one that takes its place when the screen behind it is replaced.

export interface Caret {
  start: number;
  end: number;
}

export class ComposerHandoff {
  // Files wait in the box. They belong to its session, so a replacement leaves them behind.
  filesWaiting = false;
  private held: (Caret & { from: string }) | null = null;
  private replacing: string | null = null;

  reportFiles(waiting: boolean): void {
    this.filesWaiting = waiting;
  }

  // The box of `sessionId` goes while it has the focus.
  leave(sessionId: string, caret: Caret): void {
    this.held = { ...caret, from: sessionId };
  }

  // The person's own clear or switch of `sessionId`, after which the box takes the focus. Touch is left
  // alone: a focus there raises the keyboard. Returns what takes the expectation back when the call fails,
  // and does nothing for a second call that found it already held.
  expect(sessionId: string, pointer: boolean): () => void {
    if (!pointer || this.replacing === sessionId) return () => undefined;
    this.replacing = sessionId;
    return () => {
      this.replacing = null;
    };
  }

  // Whether the box of `sessionId` is about to take the focus, so a folded one opens for it.
  wants(sessionId: string): boolean {
    return this.held ? this.held.from !== sessionId : this.replacing !== null && this.replacing !== sessionId;
  }

  // Where the box of `sessionId` puts its caret as it takes the focus, or null to leave the focus alone.
  take(sessionId: string, length: number): Caret | null {
    const held = this.held;
    const replaced = this.wants(sessionId);
    // A box of the same session is not a replacement, as when the view changes.
    this.held = null;
    if (!replaced) return null;
    this.replacing = null;
    return held ? { start: held.start, end: held.end } : { start: length, end: length };
  }
}
