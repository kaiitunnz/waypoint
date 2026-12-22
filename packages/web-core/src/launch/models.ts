import type { BackendModelOption } from "../types";

// The option `value` picks: its own, else one it is equivalent to.
export function findModelOption(options: readonly BackendModelOption[], value: string | null | undefined): BackendModelOption | undefined {
  if (!value) return undefined;
  return options.find((option) => option.id === value) ?? options.find((option) => option.equivalent_ids?.includes(value));
}

// The choices for a model picker. The row that `value`, or else the `saved` pick, finds by an
// equivalent id takes that id here, so it shows as selected and choosing it keeps the pick as it
// is stored. A value no row knows, such as one carried over from older settings, stays choosable.
export function modelChoices(
  options: readonly BackendModelOption[],
  value: string | null,
  saved: string | null = value,
): BackendModelOption[] {
  const rows = [...options];
  const taken = new Set<number>();
  for (const pick of [value, saved]) {
    const match = findModelOption(options, pick);
    if (!pick || !match) continue;
    const index = options.indexOf(match);
    if (taken.has(index)) continue;
    taken.add(index);
    rows[index] = { ...match, id: pick };
  }
  return value && !findModelOption(options, value)
    ? [{ id: value, label: `Custom · ${value}`, description: null }, ...rows]
    : rows;
}

// The effort choices, led by the current level when the options lack it.
export function effortChoices(options: readonly string[], value: string): string[] {
  return value && !options.includes(value) ? [value, ...options] : [...options];
}

// "Default (Opus 5.5)", or "Default" when the agent names no default.
export function defaultModelChoiceLabel(label: string | null | undefined): string {
  return label ? `Default (${label})` : "Default";
}

// The effort levels for the chosen model, or for the agent's default model. A
// model with unknown levels offers the agent's whole vocabulary; with no model to
// go by, the union of every model's levels.
export function effortLevelsFor(
  models: readonly BackendModelOption[],
  effortLevels: readonly string[],
  model: string | null,
  defaultModelId: string | null,
): string[] {
  const resolved = model || defaultModelId;
  const entry = findModelOption(models, resolved);
  if (entry) return [...(entry.supported_efforts ?? effortLevels)];
  return [...new Set(models.flatMap((option) => option.supported_efforts ?? []))];
}
