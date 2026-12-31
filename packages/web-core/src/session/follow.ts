// Whether a transcript follows its end, and how a fold the person toggles holds it still.

// A move back down that lands this close to the end resumes following.
export const FOLLOW_PX = 160;

// How far the view must move back down to follow again short of the end, so a finger's last tremor does not.
export const REJOIN_PX = 8;

export interface Follow {
  following: boolean;
  // Set while a toggled fold holds the view: where the view was last put, and whether
  // a message the person sends should still bring them to the end.
  hold: { scrollTop: number; resumeOnSend: boolean } | null;
  // How far the view has moved back down since it last moved up.
  down?: number;
  // The person's own scroll left the view within FOLLOW_PX of the end, so what they send takes them there.
  near?: boolean;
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

// The view's offset, its content's height and its own.
export interface Extent {
  top: number;
  height: number;
  view: number;
}

const gapOf = ({ top, height, view }: Extent) => height - view - top;

// Whether the person moved the view up, off the end, since it was `seen`. The layout moves it up too: under
// content that got shorter or a view that changed height, and on the way back from a bounce past the end,
// which stops on it.
export function leftEnd(now: Extent, seen: Extent): boolean {
  return now.top < seen.top && now.height >= seen.height && now.view === seen.view && gapOf(seen) > -1 && gapOf(now) > 0.5;
}

const away = (near: boolean, down = 0): Follow => ({ following: false, hold: null, ...(down > 0 && { down }), ...(near && { near }) });

// The view held where the person's move up left it.
export const lifted = (now: Extent): Follow => away(gapOf(now) <= FOLLOW_PX);

export function scrolled(state: Follow, now: Extent, seen: Extent): Follow {
  // A scroll that leaves the held view where it was put is not the person's.
  if (state.hold?.scrollTop === now.top) return state;
  if (leftEnd(now, seen)) return lifted(now);
  // Nothing but the person's move up lets go of the end.
  if (state.following) return state;
  // Content that lands above pushes the view down, and so does a view that changes height.
  const moved = now.view === seen.view ? now.top - seen.top - Math.max(0, now.height - seen.height) : 0;
  const down = now.top < seen.top ? 0 : (state.down ?? 0) + Math.max(0, moved);
  const gap = gapOf(now);
  if (gap < FOLLOW_PX && (down >= REJOIN_PX || (now.top > seen.top && gap <= 1))) return FOLLOWING;
  // A move further up forgets that the person was close; content that only moves the view does not.
  const up = now.top < seen.top && now.height >= seen.height && now.view === seen.view;
  return away(gap <= FOLLOW_PX || (!up && state.near === true), down);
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
  return state.hold?.resumeOnSend || state.near ? FOLLOWING : state;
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
