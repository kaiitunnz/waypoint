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

export function scrolled(state: Follow, scrollTop: number, fromEnd: number): Follow {
  // A scroll that leaves the held view where it was put is not the person's.
  if (state.hold?.scrollTop === scrollTop) return state;
  return { following: fromEnd < FOLLOW_PX, hold: null };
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
  top: number;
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

// The offset that puts the view back. A followed view may rest short of the end, so it keeps its
// distance from it.
export function coveredTop(view: CoveredView, scrollHeight: number, clientHeight: number): number {
  return view.follow.following ? scrollHeight - clientHeight - view.gap : view.top;
}
