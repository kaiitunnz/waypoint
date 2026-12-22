/**
 * Display helpers for model/effort values, single-sourced so the label maps
 * can't drift between call sites.
 */

import { findModelOption } from "./launch/models";
import type { BackendModelOption } from "./types";

const EFFORT_LABELS: Record<string, string> = {
  none: "None",
  minimal: "Minimal",
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra high",
  max: "Max",
};

export function effortLabel(value: string): string {
  return EFFORT_LABELS[value] ?? value;
}

// Family ids as they appear in a concrete claude-<family>-<version> id,
// title-cased for display (e.g. "opus" -> "Opus").
export const CLAUDE_MODEL_FAMILY_LABELS: Record<string, string> = {
  opus: "Opus",
  sonnet: "Sonnet",
  haiku: "Haiku",
  fable: "Fable",
};

// Best-effort "claude-<family>-<version segments>" -> "<Family> <version>"
// (e.g. "claude-opus-4-8" -> "Opus 4.8", "claude-sonnet-5" -> "Sonnet 5").
// Returns null when the id doesn't look like a claude concrete id.
function parseClaudeConcreteModelId(id: string): string | null {
  if (!id.startsWith("claude-")) {
    return null;
  }
  const segments = id.slice("claude-".length).split("-");
  const family = segments[0];
  const familyLabel = CLAUDE_MODEL_FAMILY_LABELS[family];
  if (!familyLabel || segments.length < 2) {
    return null;
  }
  const version = segments.slice(1).join(".");
  return `${familyLabel} ${version}`;
}

/**
 * Label for a session's resolved (concrete) model, for display only.
 *
 * `resolvedModel` is the concrete id the backend actually ran (e.g.
 * "claude-opus-4-8"); `selectionId` is the user's selection (e.g.
 * "sonnet[1m]"). The resolved id carries no `[1m]`, so a selection with one
 * takes the label of the model's `[1m]` row, which only a model whose window
 * the suffix changes has. Returns null when there's no resolved model to show —
 * callers should fall back to their existing selection-label logic.
 */
export function formatResolvedModelLabel(
  resolvedModel: string | null | undefined,
  selectionId: string | null | undefined,
  modelOptions: BackendModelOption[],
): string | null {
  if (!resolvedModel) {
    return null;
  }
  const bare = resolvedModel.replace(/\[1m\]$/, "");
  const suffixed = bare !== resolvedModel || selectionId?.endsWith("[1m]") ? findModelOption(modelOptions, `${bare}[1m]`) : undefined;
  const row = suffixed ?? findModelOption(modelOptions, bare);
  return row?.label ?? parseClaudeConcreteModelId(resolvedModel) ?? resolvedModel;
}

// Display label for a stored model id (alias, pinned, or concrete), falling back
// to the id itself.
export function modelLabelFor(
  id: string,
  modelOptions: BackendModelOption[],
): string {
  return formatResolvedModelLabel(id, null, modelOptions) ?? id;
}
