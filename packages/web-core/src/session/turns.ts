import { itemKey, primaryEvent, type LeafItem, type TranscriptItem } from "./transcript";
import { cardKindOf, pairCardKindOf, type CardKind } from "./cardKind";

// A turn is what the compact transcript spaces and routes together: the human's
// consecutive messages, the agent's consecutive messages and work, or one rule
// (a system note or model switch) standing between them.
export type TranscriptTurn =
  | { kind: "user"; key: string; items: TranscriptItem[] }
  // `routed`: the turn holds tool runs, tasks or asks, so the route line threads it.
  | { kind: "agent"; key: string; items: TranscriptItem[]; routed: boolean }
  | { kind: "rule"; key: string; item: TranscriptItem };

type Side = "user" | "agent" | "rule" | "none";

function isRoutedItem(item: TranscriptItem): boolean {
  return item.kind !== "single" || item.event.kind === "tool_call" || item.event.kind === "tool_result";
}

function sideOf(kind: CardKind): Side {
  switch (kind) {
    case "user_message":
    case "ask_answer":
    case "user_shell":
      return "user";
    case "none":
      return "none";
    case "rule":
    case "model_switch":
      return "rule";
    default:
      return "agent";
  }
}

function itemSide(item: TranscriptItem): Side {
  switch (item.kind) {
    case "single":
      return sideOf(cardKindOf(item.event));
    case "pair":
      return sideOf(pairCardKindOf(item.pair));
    default:
      return "agent";
  }
}

// Groups transcript items into turns, leaving out the ones that render nothing.
export function groupTurns(items: readonly TranscriptItem[]): TranscriptTurn[] {
  const turns: TranscriptTurn[] = [];
  for (const item of items) {
    const side = itemSide(item);
    if (side === "none") continue;
    if (side === "rule") {
      turns.push({ kind: "rule", key: itemKey(item), item });
      continue;
    }
    const last = turns[turns.length - 1];
    if (last && last.kind === side) {
      last.items.push(item);
      if (last.kind === "agent" && isRoutedItem(item)) last.routed = true;
      continue;
    }
    turns.push(
      side === "user"
        ? { kind: "user", key: itemKey(item), items: [item] }
        : { kind: "agent", key: itemKey(item), items: [item], routed: isRoutedItem(item) },
    );
  }
  return turns;
}

// The id of the event a turn begins with, where it has one.
export function turnStartId(turn: TranscriptTurn): number | null {
  const item = turn.kind === "rule" ? turn.item : turn.items[0];
  const leaf = item && "items" in item ? item.items[0] : item;
  return (leaf ? primaryEvent(leaf).id : undefined) ?? null;
}

// The key each item was drawn under: by turn, and by run for the calls of one.
export interface TurnKeys {
  turns: ReadonlyMap<string, string>;
  runs: ReadonlyMap<string, string>;
}

export const NO_TURN_KEYS: TurnKeys = { turns: new Map(), runs: new Map() };

// The keys given out at one level, turns or runs, over those drawn before.
function keyRing(drawn: ReadonlyMap<string, string>) {
  const taken = new Set(drawn.values());
  const used = new Set<string>();
  const given = new Map<string, string>();
  // The key for the group of `leaves`: the one its first leaf was drawn under, else `own`,
  // marked until no other group has it.
  const claim = (leaves: string[], own: string): string => {
    const before = drawn.get(leaves[0]);
    let key = before ?? own;
    while (used.has(key) || (key !== before && taken.has(key))) key = `${key}~`;
    used.add(key);
    for (const leaf of leaves) given.set(leaf, key);
    return key;
  };
  return { claim, given };
}

const leafKeys = (item: TranscriptItem): string[] => ("items" in item ? item.items.map(itemKey) : [itemKey(item)]);

// Keeps a turn's or run's key when its first items are dropped, so what is left of it stays
// mounted with its folds. One that gains items ahead takes a new key: the view must not
// anchor to a turn that grew upward.
export function keepTurnKeys(turns: readonly TranscriptTurn[], before: TurnKeys): { turns: TranscriptTurn[]; keys: TurnKeys } {
  const turnKeys = keyRing(before.turns);
  const runKeys = keyRing(before.runs);
  const keptRun = (item: TranscriptItem): TranscriptItem =>
    "items" in item ? { ...item, key: runKeys.claim(leafKeys(item), itemKey(item)) } : item;
  const kept = turns.map((turn): TranscriptTurn => {
    if (turn.kind === "rule") return turn;
    const key = turnKeys.claim(turn.items.flatMap(leafKeys), turn.key);
    return { ...turn, key, items: turn.items.map(keptRun) };
  });
  return { turns: kept, keys: { turns: turnKeys.given, runs: runKeys.given } };
}

// The calls a transcript item draws as a run line; a question, a sent file or a
// command the human ran is a card.
export function runCallsOf(item: TranscriptItem): LeafItem[] {
  if (item.kind === "tool_run") return item.items;
  if (item.kind !== "pair") return [];
  const kind = pairCardKindOf(item.pair);
  return kind === "ask_question" || kind === "send_file" || kind === "user_shell" ? [] : [item];
}

// The turn's last tool run: the one a working session shows as live.
export function lastRunIndex(turn: TranscriptTurn): number {
  return turn.kind === "rule" ? -1 : turn.items.findLastIndex((item) => runCallsOf(item).length > 0);
}
