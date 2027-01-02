import { ASSISTANT_MARK } from "../assistant";
import { serverHref } from "../shellNav";

export interface FixedHeading {
  mark: string;
  title: string;
}

// The assistant's screen is a page of its own, not one session among the others.
export interface ScreenChrome {
  // Shown in place of the session's title, which then neither renames nor switches sessions.
  heading: FixedHeading | null;
  // The session rail and its toggle.
  rail: boolean;
  // Whether `/new` and `/fork` run as Waypoint's; else the agent gets them as text.
  controlCommands: boolean;
  // Whether the screen offers to fork its session, from its menus and its messages.
  forks: boolean;
  // The composer's placeholder, or null for "Reply to <agent>".
  placeholder: string | null;
  // The New session form starts from this session; without it, from the home's target.
  newSessionFromHere: boolean;
  // The name the unsent text is kept under, or null for the session's own.
  draftName: string | null;
}

export function screenChrome(assistant: boolean): ScreenChrome {
  return assistant
    ? { heading: { mark: ASSISTANT_MARK, title: "Assistant" }, rail: false, controlCommands: false, forks: false, placeholder: "Ask your assistant", newSessionFromHere: false, draftName: "assistant" }
    : { heading: null, rail: true, controlCommands: true, forks: true, placeholder: null, newSessionFromHere: true, draftName: null };
}

// The page a session's own route gives way to: the current assistant has one of its own.
export function assistantRedirect(session: { source: string } | null, view: "chat" | "terminal", server: string | null): string | null {
  if (session?.source !== "assistant") return null;
  return serverHref(view === "terminal" ? "/assistant?view=terminal" : "/assistant", server);
}
