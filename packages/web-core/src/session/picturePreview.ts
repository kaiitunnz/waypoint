// The rules of a picture's preview in the transcript: when a failed one is tried again, and what a
// loaded one tells of its picture.

import type { ThumbnailSize } from "../api";
import type { Size } from "../pictures";

// One round of tries: the preview's sources in turn, each once.
export interface PreviewRound {
  // How many times the session's socket had opened when the round began.
  since: number;
  // How many sources have failed.
  failed: number;
}

// The round to go by. One whose sources have all failed starts over once the socket has opened again,
// never on a timer. The same object is returned where nothing changes.
export function previewRound(round: PreviewRound, sources: number, opens: number): PreviewRound {
  return round.failed >= sources && round.since !== opens ? { since: opens, failed: 0 } : round;
}

// The picture's own size, where a loaded preview shows it: the original (`asked` null) does, and so
// does a thumbnail under the size asked for. One at that size may be of a larger picture.
export function ownSize(loaded: Size, asked: ThumbnailSize | null): Size | null {
  return asked === null || Math.max(loaded.width, loaded.height) < asked ? loaded : null;
}
