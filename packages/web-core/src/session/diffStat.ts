export interface DiffStatSide {
  kind: "add" | "del";
  text: string;
}

// Whether a +/− count has anything to show.
export function hasDiffStat(stat: { additions: number; deletions: number }): boolean {
  return stat.additions > 0 || stat.deletions > 0;
}

// The sides of a +/− count that are shown: a side that is zero is left out, so an added file reads "+38",
// a deleted one "−12", and a file with no counted lines (a binary one) reads nothing.
export function diffStatSides({ additions, deletions }: { additions: number; deletions: number }): DiffStatSide[] {
  const sides: DiffStatSide[] = [];
  if (additions > 0) sides.push({ kind: "add", text: `+${additions}` });
  if (deletions > 0) sides.push({ kind: "del", text: `−${deletions}` });
  return sides;
}
