// A link names its server as `?server=`: by the server's id, or by the device's key for one too old
// to say it (`serverRef`). A null `server` leaves that to whoever opens the link.
export const SERVER_PARAM = "server";

export function serverHref(href: string, server: string | null): string {
  if (!server) return href;
  return `${href}${href.includes("?") ? "&" : "?"}${SERVER_PARAM}=${encodeURIComponent(server)}`;
}

const sessionPath = (id: string) => `/session/${encodeURIComponent(id)}`;

export const sessionHref = (id: string, server: string | null) => serverHref(sessionPath(id), server);

// The session opened on its Terminal view; one without a terminal pane opens as usual.
export const sessionTerminalHref = (id: string, server: string | null) =>
  serverHref(`${sessionPath(id)}?view=terminal`, server);

// The session's workspace explorer, opened at `path` when given.
export const sessionFilesHref = (id: string, server: string | null, path?: string) =>
  serverHref(`${sessionPath(id)}/files${path === undefined ? "" : `?path=${encodeURIComponent(path)}`}`, server);

export type NavKey = "sessions" | "needs-you" | "assistant" | "board" | "usage";

export interface NavDestination {
  key: NavKey;
  label: string;
  href: string;
}

// Top-level destinations, in tab and rail order.
export const NAV_DESTINATIONS: NavDestination[] = [
  { key: "sessions", label: "Sessions", href: "/" },
  { key: "needs-you", label: "Needs you", href: "/inbox" },
  { key: "assistant", label: "Assistant", href: "/assistant" },
  { key: "board", label: "Board", href: "/board" },
  { key: "usage", label: "Usage", href: "/telemetry" },
];

function normalize(pathname: string): string {
  const trimmed = pathname.replace(/\/+$/, "");
  return trimmed === "" ? "/" : trimmed;
}

const isUnder = (path: string, root: string) => path === root || path.startsWith(`${root}/`);

// The destination a path belongs to, or null for a path outside the navigation.
export function activeNavKey(pathname: string): NavKey | null {
  const path = normalize(pathname);
  if (path === "/" || isUnder(path, "/session")) return "sessions";
  if (isUnder(path, "/inbox")) return "needs-you";
  if (isUnder(path, "/assistant")) return "assistant";
  if (isUnder(path, "/board")) return "board";
  if (isUnder(path, "/telemetry")) return "usage";
  return null;
}

// A page outside the navigation, one path per section.
export const SETTINGS_HREF = "/settings";
export const settingsSectionHref = (id: string) => `${SETTINGS_HREF}/${encodeURIComponent(id)}`;
export const isSettingsPath = (pathname: string) => isUnder(normalize(pathname), SETTINGS_HREF);

// The section a settings path names, if any.
export function settingsSectionOf(pathname: string): string | undefined {
  const path = normalize(pathname);
  return path.startsWith(`${SETTINGS_HREF}/`) ? decodeURIComponent(path.slice(SETTINGS_HREF.length + 1)) : undefined;
}

// The touch tab bar shows on the top-level screens only. A session, a single
// needs-you item and the assistant take the whole screen. In columns the
// needs-you queue stays beside its item, and the bar with it.
export function showsTabBar(pathname: string, columns: boolean): boolean {
  const path = normalize(pathname);
  if (columns && isUnder(path, "/inbox")) return true;
  return ["/", "/inbox", "/board", "/telemetry"].includes(path);
}

// Where a switch of server leaves the app: a page of one server's (a session, its files, a
// needs-you item) gives way to the home, and any other page stays.
export function hrefAfterSwitch(pathname: string): string {
  const path = normalize(pathname);
  return isUnder(path, "/session") || path.startsWith("/inbox/") ? "/" : path;
}

const MAX_BADGE_COUNT = 99;

// The badge text: absent at zero, capped at 99+.
export function formatBadgeCount(count: number): string | null {
  if (count <= 0) return null;
  return count > MAX_BADGE_COUNT ? `${MAX_BADGE_COUNT}+` : String(count);
}
