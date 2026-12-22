import { describe, expect, it } from "vitest";

import { defaultModelChoiceLabel, effortChoices, effortLevelsFor, findModelOption, modelChoices } from "./models";

describe("models", () => {
  it("keeps an unlisted value choosable", () => {
    const options = [{ id: "a", label: "A" }];
    expect(modelChoices(options, "a")).toEqual(options);
    expect(modelChoices(options, "z")[0]).toMatchObject({ id: "z", label: "Custom · z" });
    expect(effortChoices(["low", "high"], "max")).toEqual(["max", "low", "high"]);
    expect(effortChoices(["low", "high"], "low")).toEqual(["low", "high"]);
    expect(defaultModelChoiceLabel("Opus")).toBe("Default (Opus)");
    expect(defaultModelChoiceLabel(null)).toBe("Default");
  });

  it("offers the levels of the chosen or default model", () => {
    const models = [
      { id: "a", label: "A", supported_efforts: ["low"] },
      { id: "b", label: "B", supported_efforts: null },
      { id: "c", label: "C", supported_efforts: ["high"] },
    ];
    expect(effortLevelsFor(models, ["low", "max"], "a", null)).toEqual(["low"]);
    expect(effortLevelsFor(models, ["low", "max"], "b", null)).toEqual(["low", "max"]);
    expect(effortLevelsFor(models, ["low", "max"], null, "c")).toEqual(["high"]);
    expect(effortLevelsFor(models, ["low", "max"], null, null)).toEqual(["low", "high"]);
  });

  const rows = [
    { id: "opus", label: "Opus", supported_efforts: ["low"], equivalent_ids: ["opus[1m]", "claude-opus-5-6"] },
    { id: "sonnet", label: "Sonnet", supported_efforts: ["max"], equivalent_ids: ["sonnet[1m]"] },
    { id: "claude-opus-4-6[1m]", label: "Opus 4.6 (1M context)" },
  ];

  it("finds a row by its own id before an equivalent one", () => {
    expect(findModelOption(rows, "opus[1m]")?.label).toBe("Opus");
    expect(findModelOption([...rows, { id: "opus[1m]", label: "Mine" }], "opus[1m]")?.label).toBe("Mine");
    expect(findModelOption(rows, "claude-opus-4-6")).toBeUndefined();
    expect(findModelOption(rows, "")).toBeUndefined();
    expect(effortLevelsFor(rows, ["low", "max"], "opus[1m]", null)).toEqual(["low"]);
  });

  it("gives the row a saved pick finds that pick's id", () => {
    const choices = modelChoices(rows, "opus[1m]");
    expect(choices.map((choice) => choice.id)).toEqual(["opus[1m]", "sonnet", "claude-opus-4-6[1m]"]);
    expect(choices[0].label).toBe("Opus");
    expect(modelChoices(rows, "claude-opus-5-6")[0].id).toBe("claude-opus-5-6");
  });

  it("keeps the saved pick's id on its row while another is staged", () => {
    const ids = modelChoices(rows, "sonnet", "opus[1m]").map((choice) => choice.id);
    expect(ids).toEqual(["opus[1m]", "sonnet", "claude-opus-4-6[1m]"]);
    // One row, both picks: the current value wins.
    expect(modelChoices(rows, "opus", "opus[1m]")[0].id).toBe("opus");
  });

  it("leaves the rows alone for a value none knows", () => {
    const choices = modelChoices(rows, "kimi-k3", "sonnet[1m]");
    expect(choices.map((choice) => choice.id)).toEqual(["kimi-k3", "opus", "sonnet[1m]", "claude-opus-4-6[1m]"]);
  });
});
