// Whether a transcript follows its end, and how a fold the person toggles holds it still.

// A scroll that lands this close to the end resumes following.
export const FOLLOW_PX = 160;

export interface Follow {
  following: boolean;
  // Set while a toggled fold holds the view: where the view was last put, and whether
  // a message the person sends should still bring them to the end.
  hold: { scrollTop: number; resumeOnSend: boolean } | null;
}

export const FOLLOWING: Follow = { following: true, hold: null };

// A fold was toggled and has yet to lay out.
export function toggled(state: Follow, scrollTop: number): Follow {
  return { following: false, hold: { scrollTop, resumeOnSend: state.following || (state.hold?.resumeOnSend ?? false) } };
}

// The toggled fold has laid out. Closing one that leaves the view at the end follows again.
export function settled(state: Follow, closing: boolean, scrollTop: number, fromEnd: number): Follow {
  if (closing && fromEnd <= 1) return FOLLOWING;
  return { following: false, hold: { scrollTop, resumeOnSend: state.hold?.resumeOnSend ?? false } };
}

// The view's offset and its content's height.
export interface Extent {
  top: number;
  height: number;
}

// Whether a scroll of a view that follows its end only reports its content's growth: the content is taller than
// when the view was last placed, and the view has not moved back. A picture can lay out between a move to the end
// and the scroll event for it, which then finds the view far short of the end, though no person left it.
export function outgrown(state: Follow, now: Extent, placed: Extent): boolean {
  return state.following && now.height > placed.height && now.top >= placed.top;
}

export function scrolled(state: Follow, scrollTop: number, fromEnd: number): Follow {
  // A scroll that leaves the held view where it was put is not the person's.
  if (state.hold?.scrollTop === scrollTop) return state;
  return { following: fromEnd < FOLLOW_PX, hold: null };
}

// The view changed width and the transcript put it back. One left at its end follows again, as after a scroll
// there. Short of the end it is held, so the scroll that reports the move is not read as the person's. An
// opened fold stays held unless the resize moved the view, so a transcript that fits keeps it.
export function resized(state: Follow, shifted: boolean, scrollTop: number, fromEnd: number): Follow {
  if (fromEnd <= 1 && (shifted || !state.hold)) return FOLLOWING;
  return { following: false, hold: { scrollTop, resumeOnSend: state.hold?.resumeOnSend ?? false } };
}

// The transcript moved the view to keep its place.
export function moved(state: Follow, scrollTop: number): Follow {
  return state.hold ? { ...state, hold: { ...state.hold, scrollTop } } : state;
}

export function sent(state: Follow): Follow {
  return state.hold?.resumeOnSend ? FOLLOWING : state;
}

// The view as something full-screen covered it.
export interface CoveredView {
  follow: Follow;
  // The distance from the end.
  gap: number;
  height: number;
  // The messages' own height: their container stretches with the view.
  messages: number;
}

// Whether messages arrived under the cover of a view that follows them.
export function arrivedUnder(view: CoveredView, messages: number): boolean {
  return view.follow.following && messages !== view.messages;
}

// Whether a view that grew while covered, as when the keyboard goes, has its height back.
export function regained(view: CoveredView, height: number): boolean {
  return height <= view.height + 1;
}

// What to do as the cover lifts: go to the end, leave the view, put it back, or keep putting it back
// until it regains its height.
export function uncovered(view: CoveredView, height: number, messages: number): "end" | "leave" | "back" | "hold" {
  if (arrivedUnder(view, messages)) return "end";
  if (!regained(view, height)) return "hold";
  // Over changed messages, a held view is where its turns keep it.
  return messages === view.messages ? "back" : "leave";
}
