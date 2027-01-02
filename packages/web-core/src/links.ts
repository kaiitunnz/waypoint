// Links between servers: the words for one, and the calls that make and change it in order.
// A link has up to two ways. `outgoing` is the shown server's way to the other one and
// `incoming` the other's way to it. What a way allows is kept by the server it reaches.
import { ageOf, MONTH_DAY } from "./age";
import { ApiError, checkLinks, createLink, inviteLink, probeLink, removeLink, type ServerHealth, updateLink } from "./api";
import type { SavedServer } from "./servers";
import type { LinkGrants, LinkView, PeerSender, ServerRef } from "./types";

export type LinkWayName = "outgoing" | "incoming";

// The order the two ways are made, checked and shown in.
export const LINK_WAYS: readonly LinkWayName[] = ["outgoing", "incoming"];

const EVERYTHING: LinkGrants = { read: true, reopen: true };

// What a new link is to be: which ways, and what each allows.
export type LinkDraft = Record<LinkWayName, LinkGrants & { on: boolean }>;

export const NEW_LINK_DRAFT: LinkDraft = {
  outgoing: { on: true, ...EVERYTHING },
  incoming: { on: true, ...EVERYTHING },
};

export type LinkWays = Partial<Record<LinkWayName, LinkGrants>>;

export function draftWays(draft: LinkDraft): LinkWays {
  const ways: LinkWays = {};
  for (const way of LINK_WAYS) {
    const { on, read, reopen } = draft[way];
    if (on) ways[way] = { read, reopen };
  }
  return ways;
}

export type LinkState = "linked" | "unfinished" | "ended" | "removed";

export function linkState(link: LinkView): LinkState {
  if (link.unfinished) return "unfinished";
  if (link.outgoing || link.incoming) return "linked";
  // With no way left, the row stays only until the other server hears of the removal, or
  // after that server ended the link.
  return link.unheard ? "removed" : "ended";
}

export function linkLastUsed(link: LinkView): string | null {
  const used = [link.outgoing?.used_at, link.incoming?.used_at].filter((at): at is string => Boolean(at));
  return used.sort((a, b) => Date.parse(b) - Date.parse(a))[0] ?? null;
}

// "just now", "5 min ago", "3 h ago", "1 day ago", "2 weeks ago", then the date.
export function linkAgo(iso: string, now: number): string | null {
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return null;
  const age = ageOf(Math.round((now - at) / 1000));
  switch (age.unit) {
    case "now":
      return "just now";
    case "minute":
      return `${age.count} min ago`;
    case "hour":
      return `${age.count} h ago`;
    case "day":
    case "week":
      return `${age.count} ${age.unit}${age.count === 1 ? "" : "s"} ago`;
    case "date":
      return MONTH_DAY.format(at);
  }
}

export interface LinkRow {
  icon: "both" | "out" | "in" | "broken";
  text: string;
  // When the link was last used; null where that says nothing.
  time: string | null;
  needsYou: boolean;
}

export function linkRow(link: LinkView, now: number): LinkRow {
  switch (linkState(link)) {
    case "unfinished":
      return { icon: "broken", text: "Link unfinished", time: null, needsYou: true };
    case "removed":
      return { icon: "broken", text: "Removal pending", time: null, needsYou: false };
    case "ended":
      return { icon: "broken", text: "Link ended", time: null, needsYou: false };
    case "linked": {
      const used = linkLastUsed(link);
      const time = (used && linkAgo(used, now)) || "Never used";
      if (link.outgoing && link.incoming) return { icon: "both", text: "Both ways", time, needsYou: false };
      return link.outgoing
        ? { icon: "out", text: `To ${link.name} only`, time, needsYou: false }
        : { icon: "in", text: `From ${link.name} only`, time, needsYou: false };
    }
  }
}

// The one sentence under a link that is not working; null for one that is.
export function linkNotice(link: LinkView, here: string): string | null {
  switch (linkState(link)) {
    case "unfinished":
      return `${link.name} stopped responding during setup.`;
    case "removed":
      return `The link ended on ${here}. ${link.name} will be told when it answers.`;
    case "ended":
      return `${link.name} ended the link with ${here}.`;
    case "linked":
      return null;
  }
}

export interface LinkWayView extends LinkGrants {
  on: boolean;
  // Whether the way can be turned the other way. Turning it off needs only this server, and
  // turning it on both.
  switchable: boolean;
  // Whether what it allows can be changed, which the server it reaches has to hear.
  grantable: boolean;
}

// `signedIn` says whether the app is signed in to the other server.
export function linkWayView(link: LinkView, way: LinkWayName, signedIn: boolean): LinkWayView {
  const held = link[way];
  const on = held !== null;
  return {
    on,
    read: held?.read ?? false,
    reopen: held?.reopen ?? false,
    switchable: on || signedIn,
    grantable: on && (way === "incoming" || signedIn),
  };
}

// Whether a saved server can be picked to link with, and why not.
export type LinkCandidate = "ready" | "linked" | "update" | "signin" | "checking";

// `health` is what the server says without a sign-in: undefined until asked, null where it did
// not answer.
export function linkCandidate(
  server: Pick<SavedServer, "id" | "token">,
  health: ServerHealth | null | undefined,
  links: readonly LinkView[],
): LinkCandidate {
  const id = health?.id ?? server.id;
  const held = links.find((link) => link.server_id === id);
  if (held && (linkState(held) === "linked" || linkState(held) === "unfinished")) return "linked";
  if (health === undefined) return "checking";
  // One too old to say its id is too old to link.
  if (health ? !health.links : server.id === null) return "update";
  return server.token ? "ready" : "signin";
}

// The reason in the dialog of an address that does not work, under "Can't reach <reached>".
export function unreachedSentence(error: ApiError, caller: string, reached: string): string {
  if (error.code === "link-untrusted") return `${caller} does not trust the certificate at this address.`;
  if (error.code === "link-wrong-server") return `This address is not ${reached}.`;
  return `${caller} got no answer at this address.`;
}

// A server the app is signed in to.
export interface LinkEnd {
  host: string;
  token: string;
  ref: ServerRef;
}

export interface LinkAddresses {
  // Where `here` calls `there`.
  thereAt: string;
  // Where `there` calls `here`.
  hereAt: string;
}

export interface LinkCalls {
  probe: typeof probeLink;
  invite: typeof inviteLink;
  create: typeof createLink;
  remove: typeof removeLink;
  update: typeof updateLink;
  check: typeof checkLinks;
}

const CALLS: LinkCalls = {
  probe: probeLink,
  invite: inviteLink,
  create: createLink,
  remove: removeLink,
  update: updateLink,
  check: checkLinks,
};

// A server refused to link because of the name of the server `end` is.
export class LinkNameTaken extends Error {
  constructor(
    readonly end: "here" | "there",
    readonly cause: ApiError,
  ) {
    super(cause.message);
    this.name = "LinkNameTaken";
  }
}

async function naming<T>(end: "here" | "there", call: Promise<T>): Promise<T> {
  try {
    return await call;
  } catch (error) {
    throw error instanceof ApiError && error.code === "link-name-taken" ? new LinkNameTaken(end, error) : error;
  }
}

const ADDRESS_REFUSALS: ReadonlySet<string> = new Set(["link-unreachable", "link-untrusted", "link-wrong-server"]);

export function isAddressRefusal(error: unknown): error is ApiError {
  return error instanceof ApiError && Boolean(error.code && ADDRESS_REFUSALS.has(error.code));
}

export interface UnreachedAddress {
  // The way that cannot be made, and the address its calling server was given.
  way: LinkWayName;
  address: string;
  error: ApiError;
}

// The servers of a way: the one that calls, the one it reaches, and which of the two that is.
function wayEnds(way: LinkWayName, here: LinkEnd, there: LinkEnd) {
  return way === "outgoing"
    ? ({ caller: here, reached: there, at: "thereAt", callerEnd: "here", reachedEnd: "there" } as const)
    : ({ caller: there, reached: here, at: "hereAt", callerEnd: "there", reachedEnd: "here" } as const);
}

// Asks the calling server of each way whether it finds the other one at the address, one way
// after the other, saying how far it is through `progress`. The first address that fails is
// returned, null with none; any other refusal is thrown.
export async function unreachedAddress(
  here: LinkEnd,
  there: LinkEnd,
  ways: readonly LinkWayName[],
  addresses: LinkAddresses,
  progress?: (way: LinkWayName, step: "checking" | "reached") => void,
  calls: LinkCalls = CALLS,
): Promise<UnreachedAddress | null> {
  for (const way of LINK_WAYS.filter((candidate) => ways.includes(candidate))) {
    const { caller, reached, at, reachedEnd } = wayEnds(way, here, there);
    progress?.(way, "checking");
    try {
      await naming(reachedEnd, calls.probe(caller.host, caller.token, reached.ref, addresses[at]));
    } catch (error) {
      if (isAddressRefusal(error)) return { way, address: addresses[at], error };
      throw error;
    }
    progress?.(way, "reached");
  }
  return null;
}

// Makes the ways named, adding to whatever link there is.
export async function makeLink(
  here: LinkEnd,
  there: LinkEnd,
  ways: LinkWays,
  addresses: LinkAddresses,
  calls: LinkCalls = CALLS,
): Promise<void> {
  const { outgoing, incoming } = ways;
  const grants = outgoing ?? incoming;
  if (!grants) return;
  // The server that coordinates takes the way to the other one, so the other mints the key.
  const { caller, reached, at, callerEnd, reachedEnd } = wayEnds(outgoing ? "outgoing" : "incoming", here, there);
  const wayBack = outgoing && incoming ? incoming : null;
  const key = await naming(callerEnd, calls.invite(reached.host, reached.token, caller.ref, grants));
  await naming(
    reachedEnd,
    calls.create(caller.host, caller.token, {
      server: reached.ref,
      address: addresses[at],
      key,
      back: wayBack ? addresses.hereAt : null,
      // The grants of the way back, which go unused without one.
      ...(wayBack ?? EVERYTHING),
    }),
  );
}

// Ends one way, or the link. Only `here` is needed.
export async function removeLinkWays(
  here: LinkEnd,
  serverId: string,
  ways: LinkWayName | "both",
  calls: LinkCalls = CALLS,
): Promise<void> {
  await calls.remove(here.host, here.token, serverId, ways === "outgoing" ? "out" : ways === "incoming" ? "in" : "both");
}

// Changes what a way allows, on the server it reaches. An outgoing way reaches the other server,
// so it needs `there`.
export async function setLinkGrant(
  here: LinkEnd,
  there: LinkEnd | null,
  serverId: string,
  way: LinkWayName,
  change: Partial<LinkGrants>,
  calls: LinkCalls = CALLS,
): Promise<void> {
  if (way === "incoming") {
    await calls.update(here.host, here.token, serverId, change);
    return;
  }
  if (!there) throw new Error("Sign in to the other server to change this");
  await calls.update(there.host, there.token, here.ref.id, change);
  // This server keeps what it last heard the way allows.
  await calls.check(here.host, here.token);
}

// `<what> @ <server>`, as a server is named beside anything else.
export function atServer(what: string, server: string): string {
  return `${what} @ ${server}`;
}

// The mark on a message from a linked server.
export function peerSenderLabel(sender: PeerSender): string {
  if (!sender.session_id) return sender.server_name;
  return atServer(sender.session_title || "A session", sender.server_name);
}

// The address an agent writes to, to answer; null where no session sent the message.
export function peerSenderAddress(sender: PeerSender): string | null {
  return sender.session_id ? `${sender.session_id}@${sender.server_name}` : null;
}

// A linked message's text without the first line its server wrote for the agent, which the
// sender's mark says to the reader.
export function peerMessageBody(text: string): string {
  return text.replace(/^\[wp-msg [^\n]*\]\n/, "");
}

// The sender a message's event or held record names; null for any other message.
export function parsePeerSender(value: unknown): PeerSender | null {
  if (!value || typeof value !== "object") return null;
  const { server_id, server_name, session_id, session_title } = value as Record<string, unknown>;
  if (typeof server_id !== "string" || typeof server_name !== "string") return null;
  return {
    server_id,
    server_name,
    session_id: typeof session_id === "string" ? session_id : null,
    session_title: typeof session_title === "string" ? session_title : null,
  };
}
