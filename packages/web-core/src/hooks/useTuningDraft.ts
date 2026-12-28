"use client";

import { useState } from "react";

import {
  currentPicks,
  NO_STAGED_PICKS,
  stagePick,
  switchesBackAtOnce,
  tuningDraft,
  type RestartFields,
  type StagedPicks,
  type TuningDraft,
  type TuningField,
  type TuningInput,
} from "../session/tuning";

// `confirmed` marks a change the restart prompt already confirmed.
type Change = (value: string, confirmed?: boolean) => void | Promise<void>;

export interface TuningDraftControls extends TuningDraft {
  select: (field: TuningField, value: string) => void;
  // Applies the staged picks one after another.
  applyRestart: () => Promise<void>;
}

export function useTuningDraft(
  input: TuningInput,
  restart: RestartFields,
  changes: Record<TuningField, Change>,
  // Picks the chosen model again in place.
  switchBack: () => void | Promise<void>,
): TuningDraftControls {
  const [staged, setStaged] = useState<StagedPicks>(NO_STAGED_PICKS);
  const draft = tuningDraft(input, staged, restart);
  // A staged switch back that stops waiting for a restart is dropped, or it would wait again with
  // the next turn.
  if (staged.model !== null && draft.pending.model === null && staged.model === currentPicks(input).model) {
    setStaged((picks) => ({ ...picks, model: null }));
  }

  return {
    ...draft,
    select: (field, value) => {
      if (!restart[field]) {
        void changes[field](value);
        return;
      }
      if (field === "model" && switchesBackAtOnce(input, draft.pending, value)) {
        setStaged((picks) => ({ ...picks, model: null }));
        void switchBack();
        return;
      }
      setStaged((picks) => stagePick(input, picks, field, value));
    },
    applyRestart: async () => {
      const { mode, model, effort } = draft.pending;
      setStaged(NO_STAGED_PICKS);
      if (mode !== null) await changes.mode(mode, true);
      if (model !== null) await changes.model(model, true);
      if (effort !== null) await changes.effort(effort, true);
    },
  };
}
