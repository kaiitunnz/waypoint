// What a message box leaves for the one that takes its place when the screen behind it is replaced,
// or for a fork's.

export interface Caret {
  start: number;
  end: number;
}

// How long a box that lost the focus counts as having had it: a replacement follows its session's end at
// once, and a later one must not raise a keyboard that has long been down.
export const HELD_MS = 5000;

export class ComposerHandoff {
  // Files wait in the box. They belong to its session, so a replacement leaves them behind.
  filesWaiting = false;
  private held: (Caret & { from: string; at: number }) | null = null;
  private replacing: string | null = null;

  constructor(private readonly now: () => number = Date.now) {}

  reportFiles(waiting: boolean): void {
    this.filesWaiting = waiting;
  }

  // The box of `sessionId` goes with the focus, or loses it as its session ends.
  leave(sessionId: string, caret: Caret): void {
    this.held = { ...caret, from: sessionId, at: this.now() };
  }

  // The person has pressed or focused something else since.
  forget(): void {
    this.held = null;
  }

  private fresh() {
    return this.held && this.now() - this.held.at <= HELD_MS ? this.held : null;
  }

  // Runs the person's own clear, switch or fork of `sessionId`, after which the new box takes the focus. Touch is left
  // alone: a focus there raises the keyboard. A failed call drops only the expectation it set.
  async duringReplacement<Answer>(sessionId: string | undefined, pointer: boolean, call: () => Promise<Answer>): Promise<Answer> {
    const mine = pointer && sessionId !== undefined && this.replacing !== sessionId;
    if (mine) this.replacing = sessionId;
    try {
      return await call();
    } catch (error) {
      if (mine && this.replacing === sessionId) this.replacing = null;
      throw error;
    }
  }

  // Whether the box of `sessionId` is about to take the focus, so a folded one opens for it.
  wants(sessionId: string): boolean {
    const held = this.fresh();
    return held ? held.from !== sessionId : this.replacing !== null && this.replacing !== sessionId;
  }

  // Where the box of `sessionId` puts its caret as it takes the focus, or null to leave the focus alone.
  take(sessionId: string, length: number): Caret | null {
    const held = this.fresh();
    const replaced = this.wants(sessionId);
    // A box of the same session is not a replacement, as when the view changes.
    this.held = null;
    if (!replaced) return null;
    this.replacing = null;
    return held ? { start: held.start, end: held.end } : { start: length, end: length };
  }
}
