import { describe, expect, it } from "vitest";

import type { ExistingEnvEntry, NewEnvEntry } from "../hooks/useSessionSettings";
import { addEnvEntry, editEnvValue, stageEnvRemoval, undoEnvEntry, updateEnvEntry } from "../launch/env";
import { applyEnvEntries, settingsEnvEntries } from "./settingsEnv";

const keep = (key: string): ExistingEnvEntry => ({ key, op: "keep", value: "" });
const EXISTING = [keep("GH_TOKEN"), keep("UV_CACHE_DIR"), keep("DEBUG")];

describe("settingsEnvEntries", () => {
  it("shows each existing key as an unedited row with no value", () => {
    expect(settingsEnvEntries(EXISTING, [])).toEqual([
      { id: 1, key: "GH_TOKEN", value: "" },
      { id: 2, key: "UV_CACHE_DIR", value: "" },
      { id: 3, key: "DEBUG", value: "" },
    ]);
  });

  it("shows a replace as an edit and a remove as a removal", () => {
    const rows = settingsEnvEntries([{ key: "A", op: "replace", value: "x" }, { key: "B", op: "remove", value: "" }], []);
    expect(rows).toEqual([
      { id: 1, key: "A", value: "x", original: "" },
      { id: 2, key: "B", value: "", removed: true },
    ]);
  });

  it("leaves out a hidden key without renumbering the rest", () => {
    const rows = settingsEnvEntries(EXISTING, [], ["GH_TOKEN"]);
    expect(rows.map((row) => [row.id, row.key])).toEqual([
      [2, "UV_CACHE_DIR"],
      [3, "DEBUG"],
    ]);
  });

  it("numbers added rows after the whole existing list", () => {
    const added: NewEnvEntry[] = [{ id: 7, key: "NEW", value: "v" }, { id: 9, key: "TWO", value: "w" }];
    expect(settingsEnvEntries(EXISTING, added).slice(3)).toEqual([
      { id: 4, key: "NEW", value: "v", added: true },
      { id: 5, key: "TWO", value: "w", added: true },
    ]);
    expect(settingsEnvEntries(EXISTING, added, ["DEBUG"]).slice(2).map((row) => row.id)).toEqual([4, 5]);
  });
});

describe("applyEnvEntries", () => {
  const round = (existing: ExistingEnvEntry[], added: NewEnvEntry[], hidden: string[] = []) =>
    applyEnvEntries(settingsEnvEntries(existing, added, hidden), existing);

  it("round-trips untouched, replaced, removed and added rows", () => {
    const existing: ExistingEnvEntry[] = [keep("A"), { key: "B", op: "replace", value: "new" }, { key: "C", op: "remove", value: "" }];
    const added: NewEnvEntry[] = [{ id: 1, key: "D", value: "d" }];
    expect(round(existing, added)).toEqual({ existing, added });
  });

  it("keeps a hidden key as it was, whatever the rows say", () => {
    const existing: ExistingEnvEntry[] = [{ key: "HIDDEN", op: "remove", value: "" }, keep("B")];
    expect(round(existing, [], ["HIDDEN"]).existing).toEqual(existing);
  });

  it("applies the launch editor's operations to the existing keys", () => {
    let rows = settingsEnvEntries(EXISTING, []);
    rows = editEnvValue(rows, 2, "/mnt/cache");
    rows = stageEnvRemoval(rows, 3);
    expect(applyEnvEntries(rows, EXISTING).existing).toEqual([keep("GH_TOKEN"), { key: "UV_CACHE_DIR", op: "replace", value: "/mnt/cache" }, { key: "DEBUG", op: "remove", value: "" }]);
    rows = undoEnvEntry(undoEnvEntry(rows, 2), 3);
    expect(applyEnvEntries(rows, EXISTING).existing).toEqual(EXISTING);
  });

  it("starts a replace from an empty value, so an unfilled replace is a no-op for the hook", () => {
    const rows = editEnvValue(settingsEnvEntries(EXISTING, []), 1, "");
    expect(applyEnvEntries(rows, EXISTING).existing[0]).toEqual({ key: "GH_TOKEN", op: "replace", value: "" });
  });

  it("keeps every row's id unique when a hidden key comes back after a row was added", () => {
    // The last key is hidden, so the editor numbers the first added row 2: the hidden key's own id.
    const existing = [keep("A"), keep("HIDDEN")];
    let rows = settingsEnvEntries(existing, [], ["HIDDEN"]);
    rows = addEnvEntry(rows);
    rows = updateEnvEntry(rows, 2, { key: "NEW", value: "v" });
    const applied = applyEnvEntries(rows, existing);
    expect(applied.added).toEqual([{ id: 1, key: "NEW", value: "v" }]);
    expect(applied.existing).toEqual(existing);
    const shown = settingsEnvEntries(applied.existing, applied.added);
    expect(shown.map((row) => [row.id, row.key])).toEqual([
      [1, "A"],
      [2, "HIDDEN"],
      [3, "NEW"],
    ]);
    // Editing the added row leaves the key that came back alone.
    const edited = applyEnvEntries(updateEnvEntry(shown, 3, { value: "changed" }), existing);
    expect(edited.existing).toEqual(existing);
    expect(edited.added).toEqual([{ id: 1, key: "NEW", value: "changed" }]);
  });

  it("keeps the remaining added rows and their values when an earlier added row is undone", () => {
    let rows = settingsEnvEntries(EXISTING, []);
    rows = addEnvEntry(rows);
    rows = updateEnvEntry(rows, 4, { key: "ONE", value: "1" });
    rows = addEnvEntry(rows);
    rows = updateEnvEntry(rows, 5, { key: "TWO", value: "2" });
    let applied = applyEnvEntries(rows, EXISTING);
    expect(applied.added).toEqual([{ id: 1, key: "ONE", value: "1" }, { id: 2, key: "TWO", value: "2" }]);
    // Undoing the first added row renumbers the second; its key and value stay.
    applied = applyEnvEntries(undoEnvEntry(settingsEnvEntries(applied.existing, applied.added), 4), applied.existing);
    expect(applied.added).toEqual([{ id: 1, key: "TWO", value: "2" }]);
    expect(settingsEnvEntries(applied.existing, applied.added).at(-1)).toEqual({ id: 4, key: "TWO", value: "2", added: true });
  });
});
