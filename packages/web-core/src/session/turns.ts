import { itemKey, type LeafItem, type TranscriptItem } from "./transcript";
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

// The key each item was drawn under: by turn, and by run for the calls of one.
export interface TurnKeys {
  turns: ReadonlyMap<string, string>;
  runs: ReadonlyMap<string, string>;
}

export const NO_TURN_KEYS: TurnKeys = { turns: new Map(), runs: new Map() };

// A key for the group starting with `first`: the one that item was drawn under, else the
// group's own, marked where another group has it.
function claim(first: string, own: string, drawn: ReadonlyMap<string, string>, taken: ReadonlySet<string>, used: Set<string>): string {
  const before = drawn.get(first);
  let key = before ?? own;
  if (before !== undefined && used.has(before)) key = own;
  while (used.has(key) || (key !== before && taken.has(key))) key = `${key}~`;
  used.add(key);
  return key;
}

const leafKeys = (item: TranscriptItem): string[] => ("items" in item ? item.items.map(itemKey) : [itemKey(item)]);

// Keeps a turn's or run's key when its first items are dropped, so what is left of it stays
// mounted with its folds. One that gains items ahead of it takes a new key, as the
// transcript's scrolling expects.
export function keepTurnKeys(turns: readonly TranscriptTurn[], before: TurnKeys): { turns: TranscriptTurn[]; keys: TurnKeys } {
  const keys = { turns: new Map<string, string>(), runs: new Map<string, string>() };
  const taken = { turns: new Set(before.turns.values()), runs: new Set(before.runs.values()) };
  const used = { turns: new Set<string>(), runs: new Set<string>() };
  const keptRun = (item: TranscriptItem): TranscriptItem => {
    if (!("items" in item)) return item;
    const leaves = leafKeys(item);
    const key = claim(leaves[0], itemKey(item), before.runs, taken.runs, used.runs);
    for (const leaf of leaves) keys.runs.set(leaf, key);
    return { ...item, key };
  };
  const kept = turns.map((turn): TranscriptTurn => {
    if (turn.kind === "rule") return turn;
    const leaves = turn.items.flatMap(leafKeys);
    const key = claim(leaves[0], turn.key, before.turns, taken.turns, used.turns);
    for (const leaf of leaves) keys.turns.set(leaf, key);
    return { ...turn, key, items: turn.items.map(keptRun) };
  });
  return { turns: kept, keys };
}

// The calls a transcript item draws as a run line; a question or a sent file is a card.
export function runCallsOf(item: TranscriptItem): LeafItem[] {
  if (item.kind === "tool_run") return item.items;
  if (item.kind !== "pair") return [];
  const kind = pairCardKindOf(item.pair);
  return kind === "ask_question" || kind === "send_file" ? [] : [item];
}

// The turn's last tool run: the one a working session shows as live.
export function lastRunIndex(turn: TranscriptTurn): number {
  return turn.kind === "rule" ? -1 : turn.items.findLastIndex((item) => runCallsOf(item).length > 0);
}
