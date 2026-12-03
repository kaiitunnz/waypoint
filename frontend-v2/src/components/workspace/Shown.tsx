"use client";

import { createContext, useContext } from "react";

// Whether the surface holding a part of the explorer is the one in front. A visited tab of the side pane
// stays laid out, hidden, under the one in front, and its rows read nothing for a view nobody sees.
const ShownContext = createContext(true);

export const ShownProvider = ShownContext.Provider;

export function useShown(): boolean {
  return useContext(ShownContext);
}
