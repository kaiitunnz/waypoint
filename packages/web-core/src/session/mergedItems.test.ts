import { describe, expect, it } from "vitest";

import type { EventRecord } from "../types";
// Shared with backend/tests/test_item_streams.py, which holds the server's merge to them.
import fixtures from "./mergedItems.fixtures.json";
import interleaved from "./mergedItems.interleaved.json";
import { foldOlderEvents, mergeEvents, minRawSequence } from "./transcript";

interface Fixture {
  name: string;
  events: EventRecord[];
  merged: { text: string; metadata: Record<string, unknown> };
}

const coalesce = (events: EventRecord[], into: EventRecord[] = []) => events.reduce(mergeEvents, into);

// What the server stores once the item has finished.
function wholeItem({ events, merged }: Fixture): EventRecord {
  const first = events[0];
  const last = events[events.length - 1];
  return {
    ...last,
    sequence: first.sequence,
    text: merged.text,
    metadata: { ...merged.metadata, whole_item_through: last.sequence },
  };
}

describe.each(fixtures as unknown as Fixture[])("$name", (fixture) => {
  const { events, merged } = fixture;
  const whole = wholeItem(fixture);
  const splits = events.map((_, index) => index);

  function expectWhole(state: EventRecord[]) {
    expect(state).toHaveLength(1);
    expect(state[0].text).toBe(merged.text);
    expect(state[0].metadata).toEqual(whole.metadata);
    expect(state[0].sequence).toBe(events[events.length - 1].sequence);
    expect(minRawSequence(state)).toBe(events[0].sequence);
  }

  it("merges on the client as the server does", () => {
    const [held] = coalesce(events);
    expect(held.text).toBe(merged.text);
    expect(held.metadata).toEqual(merged.metadata);
  });

  // Only a streaming item splits across pages, and it holds only pieces.
  const allPieces = events.every((event) => /delta$|summaryPartAdded$/i.test(String(event.metadata.method)));
  it.runIf(allPieces)("pages the older pieces of a streaming item in front of the newer ones", () => {
    for (const k of splits.slice(1)) {
      const state = foldOlderEvents(coalesce(events.slice(k)), events.slice(0, k));
      expect(state).toHaveLength(1);
      expect(state[0].text).toBe(merged.text);
      expect(state[0].metadata).toEqual(merged.metadata);
    }
  });

  it("merges an older page of the whole sequence as the server does", () => {
    const [held] = foldOlderEvents([], events);
    expect(held.text).toBe(merged.text);
    expect(held.metadata).toEqual(merged.metadata);
  });

  it("shows the whole item alone after a reload", () => {
    expectWhole(mergeEvents([], whole));
  });

  it("replaces whatever beginning of the item is held, as a catch-up delivers it", () => {
    for (const k of splits) {
      const held = coalesce(events.slice(0, k + 1));
      const state = mergeEvents(held, whole);
      expectWhole(state);
      // The entry keeps its identity, so the transcript does not remount it.
      expect(state[0].id).toBe(held[0].id);
    }
  });

  it("replaces whatever end of the item is held, as an older page delivers it", () => {
    for (const k of splits) {
      expectWhole(foldOlderEvents(coalesce(events.slice(k)), [whole]));
    }
  });

  it("ignores its events and itself when they arrive again", () => {
    const state = mergeEvents([], whole);
    expect(coalesce([...events, whole], state)).toBe(state);
  });
});

describe("a whole item", () => {
  const [fixture] = fixtures as unknown as Fixture[];
  const whole = wholeItem(fixture);
  const last = fixture.events[fixture.events.length - 1];

  const later: EventRecord = { ...last, id: (last.id ?? 0) + 1, sequence: last.sequence + 1, text: " More." };

  it("takes an event that arrives after the ones it holds", () => {
    const state = mergeEvents(mergeEvents([], whole), later);
    expect(state).toHaveLength(1);
    expect(state[0].text).toBe(`${whole.text} More.`);
    expect(mergeEvents(state, whole)).toBe(state);
  });

  it("keeps the later text when an older page delivers it or its pieces again", () => {
    const state = mergeEvents(mergeEvents([], whole), later);
    for (const older of [[whole], fixture.events.slice(0, 2)]) {
      const [held] = foldOlderEvents(state, older);
      expect(held.text).toBe(`${whole.text} More.`);
      expect(held.sequence).toBe(later.sequence);
      expect(minRawSequence([held])).toBe(whole.sequence);
    }
  });

  it("gives way to one that holds more of the item", () => {
    const wider: EventRecord = {
      ...whole,
      id: later.id,
      text: `${whole.text} More.`,
      metadata: { ...whole.metadata, whole_item_through: later.sequence },
    };
    const state = mergeEvents(mergeEvents([], whole), wider);
    expect(state).toHaveLength(1);
    expect(state[0].text).toBe(wider.text);
    expect(state[0].sequence).toBe(later.sequence);
  });
});

// Two replies streaming together: A0 B0 A1 B1 A2 B2.
describe("two items streaming together", () => {
  const events = interleaved.events as unknown as EventRecord[];
  const texts = interleaved.texts as Record<string, string>;
  const itemIds = Object.keys(texts);
  const wholes = itemIds.map((itemId) => {
    const pieces = events.filter((event) => event.metadata.item_id === itemId);
    const last = pieces[pieces.length - 1];
    return {
      ...last,
      sequence: pieces[0].sequence,
      text: texts[itemId],
      metadata: { ...last.metadata, whole_item_through: last.sequence },
    };
  });
  const coalesce = (list: EventRecord[], into: EventRecord[] = []) => list.reduce(mergeEvents, into);
  const textsOf = (state: EventRecord[]) => state.map((event) => event.text);

  function expectBothOnce(state: EventRecord[]) {
    expect([...textsOf(state)].sort()).toEqual(Object.values(texts).sort());
  }

  it("keeps each item whole beside the other", () => {
    expect(textsOf(coalesce(events))).toEqual(Object.values(texts));
  });

  it("replaces whatever pieces of either item are held, as a catch-up delivers them", () => {
    for (let k = 0; k <= events.length; k += 1) {
      const held = coalesce(events.slice(0, k));
      expectBothOnce(wholes.reduce(mergeEvents, held));
    }
  });

  it("shows the items once when an older page of whole items meets held pieces", () => {
    for (let k = 1; k < events.length; k += 1) {
      const tail = events.slice(k);
      const older = wholes.filter((whole) => whole.sequence < tail[0].sequence);
      const state = foldOlderEvents(coalesce(tail), older);
      expectBothOnce(state);
      // The items in the order an older page of their pieces gives them.
      const pieces = foldOlderEvents(coalesce(tail), events.slice(0, k));
      expect(textsOf(state)).toEqual(textsOf(pieces));
    }
  });

  it("shows the items once when whole items arrive after an older page of their pieces", () => {
    for (let k = 1; k < events.length; k += 1) {
      const held = foldOlderEvents(coalesce(events.slice(k)), events.slice(0, k));
      expectBothOnce(wholes.reduce(mergeEvents, held));
    }
  });
});
