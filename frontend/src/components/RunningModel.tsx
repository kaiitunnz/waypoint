"use client";

import type { ModelFallback, SwitchBackQuestion } from "@waypoint/web-core/session/modelFallback";

// Puts what a switch back asks to the human.
export const confirmSwitchBack = (question: SwitchBackQuestion) => window.confirm(question.detail);

interface RunningModelProps {
  fallback: ModelFallback;
  // The switch back is picked already, or on its way.
  disabled: boolean;
  onSwitchBack: () => void;
}

// The line under a Model field while the agent runs another model.
export function RunningModel({ fallback, disabled, onSwitchBack }: RunningModelProps) {
  return (
    <div className="running-model">
      <span>Running {fallback.runningLabel}</span>
      <button type="button" className="secondary" disabled={disabled} onClick={onSwitchBack}>
        Switch back
      </button>
    </div>
  );
}

interface ModelDockProps {
  fallback: ModelFallback;
  busy: boolean;
  onSwitchBack: () => void;
}

// The strip above the composer while the agent runs another model.
export function ModelDock({ fallback, busy, onSwitchBack }: ModelDockProps) {
  return (
    <div className="held-dock">
      <div className="held-dock-strip">
        <button
          type="button"
          className="held-dock-toggle"
          aria-label={`Running ${fallback.runningLabel}. Switch back to ${fallback.chosenLabel}`}
          disabled={busy}
          onClick={onSwitchBack}
        >
          <span className="held-dock-glyph" aria-hidden>
            ⇄
          </span>
          <span className="held-dock-label">Running {fallback.runningLabel}</span>
          <span className="held-dock-action" aria-hidden>
            {busy ? "Switching…" : "Switch back"}
          </span>
        </button>
      </div>
    </div>
  );
}
