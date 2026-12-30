import { ASSISTANT_MARK } from "../assistant";

export interface ScreenHeading {
  mark: string;
  title: string;
}

// What the session screen's own chrome offers, by whose screen it is. The assistant's is a page of
// its own, not one session among the others.
export interface ScreenChrome {
  // Shown in place of the session's title, which then neither renames nor switches sessions.
  heading: ScreenHeading | null;
  // The session rail and its toggle.
  rail: boolean;
  // `/new` and `/fork` open another session; elsewhere they go to the agent as text.
  controlCommands: boolean;
  // The composer's placeholder, or null for "Reply to <agent>".
  placeholder: string | null;
  // The New session form starts from this session; without it, from the home's target.
  newSessionFromHere: boolean;
  // The name the unsent text is kept under, or null for the session's own.
  draftName: string | null;
}

export function screenChrome(assistant: boolean): ScreenChrome {
  return assistant
    ? { heading: { mark: ASSISTANT_MARK, title: "Assistant" }, rail: false, controlCommands: false, placeholder: "Ask your assistant", newSessionFromHere: false, draftName: "assistant" }
    : { heading: null, rail: true, controlCommands: true, placeholder: null, newSessionFromHere: true, draftName: null };
}

// The page a session's own route gives way to: the current assistant has one of its own.
export function assistantRedirect(session: { source: string } | null, view: "chat" | "terminal"): string | null {
  if (session?.source !== "assistant") return null;
  return view === "terminal" ? "/assistant?view=terminal" : "/assistant";
}
