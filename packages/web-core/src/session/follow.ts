// Whether a transcript follows its end, and how a fold the person toggles holds it still.

// A move back down that lands this close to the end resumes following.
export const FOLLOW_PX = 160;

// How far the view must move back down to follow again short of the end, so a finger's last tremor does not.
export const REJOIN_PX = 8;

export interface Follow {
  following: boolean;
  // Set while a toggled fold or a resize holds the view: where the view was last put.
  hold: { scrollTop: number } | null;
  // How far the view has moved back down since it last moved up.
  down?: number;
  // What the person sends takes this view back to the end.
  resumeOnSend?: boolean;
}

export const FOLLOWING: Follow = { following: true, hold: null };

const away = (resumeOnSend: boolean, down = 0): Follow => ({ following: false, hold: null, ...(down > 0 && { down }), ...(resumeOnSend && { resumeOnSend }) });

const held = (scrollTop: number, resumeOnSend = false): Follow => ({ ...away(resumeOnSend), hold: { scrollTop } });

// The view was moved to show something. Landing at the end follows again, as what comes next is there. Short of the
// end the view stays, since pinning it could push the top of what it shows out of view.
export function revealed(fromEnd: number): Follow {
  return fromEnd <= 1 ? FOLLOWING : { following: false, hold: null };
}

// A fold was toggled and has yet to lay out.
export function toggled(state: Follow, scrollTop: number): Follow {
  return held(scrollTop, state.following || state.resumeOnSend);
}

// The toggled fold has laid out. Closing one that leaves the view at the end follows again.
export function settled(state: Follow, closing: boolean, scrollTop: number, fromEnd: number): Follow {
  if (closing && fromEnd <= 1) return FOLLOWING;
  return held(scrollTop, state.resumeOnSend);
}

export interface Extent {
  top: number;
  height: number;
  // The view's own height.
  view: number;
}

const gapOf = ({ top, height, view }: Extent) => height - view - top;

// Whether the person moved the view up, off the end, since it was `seen`. The layout moves it up too: under
// content that got shorter or a view that changed height, and on the way back from a bounce past the end,
// which stops on it.
function leftEnd(now: Extent, seen: Extent): boolean {
  return now.top < seen.top && now.height >= seen.height && now.view === seen.view && gapOf(seen) > -1 && gapOf(now) > 0.5;
}

export function scrolled(state: Follow, now: Extent, seen: Extent): Follow {
  // A scroll that leaves the held view where it was put is not the person's.
  if (state.hold?.scrollTop === now.top) return state;
  if (leftEnd(now, seen)) return away(gapOf(now) <= FOLLOW_PX);
  // Nothing but the person's move up lets go of the end.
  if (state.following) return state;
  // Content that lands above pushes the view down, and so does a view that changes height.
  const step = now.view === seen.view ? now.top - seen.top - Math.max(0, now.height - seen.height) : 0;
  const down = now.top < seen.top ? 0 : (state.down ?? 0) + Math.max(0, step);
  const gap = gapOf(now);
  if (gap < FOLLOW_PX && (down >= REJOIN_PX || (now.top > seen.top && gap <= 1))) return FOLLOWING;
  // A scroll off a held view is the person's, and forgets what the hold remembered.
  return away(gap <= FOLLOW_PX || (!state.hold && state.resumeOnSend === true), down);
}

// The view changed width and the transcript put it back. One left at its end follows again, as after a scroll
// there. Short of the end it is held, so the scroll that reports the move is not read as the person's. An
// opened fold stays held unless the resize moved the view, so a transcript that fits keeps it.
export function resized(state: Follow, shifted: boolean, scrollTop: number, fromEnd: number): Follow {
  if (fromEnd <= 1 && (shifted || !state.hold)) return FOLLOWING;
  return held(scrollTop, state.resumeOnSend);
}

// The transcript moved the view to keep its place.
export function moved(state: Follow, scrollTop: number): Follow {
  return state.hold ? { ...state, hold: { scrollTop } } : state;
}

export function sent(state: Follow): Follow {
  return state.resumeOnSend ? FOLLOWING : state;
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
