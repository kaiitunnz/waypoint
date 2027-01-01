import type { DraftStore } from "./draftStore";

const DRAFT_PAUSE_MS = 500;

// One open field's text over the store: written after a pause, and at once when empty. The timer
// writes the latest text, never one it captured, so a late timer cannot bring back a text that was
// sent. A text the store already holds, such as the one the field opened with, is never written again.
export class DraftWriter {
  private text: string;
  // What the store holds, as far as this writer knows.
  private written: string;
  private timer: ReturnType<typeof setTimeout> | null = null;
  // The text of a send in flight, which is not stored while it is out and the field has not changed.
  private sending: string | null = null;
  // The field has changed since the send started: what it holds is ordinary text, the sent text typed again included.
  private edited = false;
  private disposed = false;

  constructor(
    private readonly store: DraftStore,
    private readonly host: string,
    private readonly sessionId: string,
    // The text the field opened with, which the store holds already.
    initial: string,
  ) {
    this.text = initial;
    this.written = initial;
  }

  set(text: string): void {
    if (this.disposed) return;
    if (this.sending !== null && text !== this.text) this.edited = true;
    this.text = text;
    this.schedule();
  }

  // A send has started: the stored text goes at once and is not stored again while the send is out,
  // so a reload during it cannot bring it back. Text typed meanwhile is stored as usual.
  hold(): void {
    if (this.disposed) return;
    this.sending = this.text;
    this.edited = false;
    this.cancel();
    this.store.clear(this.host, this.sessionId);
    this.written = "";
  }

  // The send has ended. A text that left the box is not stored again, unless the field has changed
  // since the send started, and the field keeps `kept` of it, which stands as its text until the field
  // reports. A text going back to the box is stored at once unless newer text is there, however it
  // failed and even once the field is gone.
  release(sent: boolean, kept = ""): void {
    const text = this.sending;
    this.sending = null;
    if (text === null) return;
    if (sent) {
      if (this.edited) return;
      if (this.disposed) {
        // The field went with the text still in it: it keeps `kept`, which nothing else stores.
        if (kept !== "") this.store.restore(this.host, this.sessionId, kept);
        return;
      }
      this.text = kept;
      this.schedule();
      return;
    }
    if (!this.disposed) {
      this.cancel();
      this.commit();
    }
    // The field may be empty for the send; what the store now holds stands as its text until it reports.
    if (this.store.restore(this.host, this.sessionId, text) && !this.disposed) {
      this.text = text;
      this.written = text;
    }
  }

  // Leaving the session or the page: whatever the field holds is stored now.
  flush(): void {
    this.cancel();
    this.commit();
  }

  dispose(): void {
    this.flush();
    this.disposed = true;
  }

  private schedule(): void {
    this.cancel();
    if (!this.pending()) return;
    if (this.text === "") {
      this.commit();
      return;
    }
    this.timer = setTimeout(() => {
      this.timer = null;
      this.commit();
    }, DRAFT_PAUSE_MS);
  }

  private pending(): boolean {
    const held = this.sending !== null && !this.edited;
    return !this.disposed && this.text !== this.written && !held;
  }

  private commit(): void {
    if (!this.pending()) return;
    this.store.write(this.host, this.sessionId, this.text);
    this.written = this.text;
  }

  private cancel(): void {
    if (this.timer === null) return;
    clearTimeout(this.timer);
    this.timer = null;
  }
}
