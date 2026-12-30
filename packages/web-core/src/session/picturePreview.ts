// When a transcript picture's failed preview is tried again.

// One round of tries: the preview's sources in turn, each once.
export interface PreviewRound {
  // How many times the session's socket had opened when the round began.
  since: number;
  // How many sources have failed.
  failed: number;
}

// The round to go by. One whose sources have all failed starts over once the socket has opened again.
// The same object is returned where nothing changes.
export function previewRound(round: PreviewRound, sources: number, socketOpens: number): PreviewRound {
  return round.failed >= sources && round.since !== socketOpens ? { since: socketOpens, failed: 0 } : round;
}
