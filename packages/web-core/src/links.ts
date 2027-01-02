// Links between servers: the words for one, and the calls that make and change it in order.
// A link has up to two ways. `outgoing` is the shown server's way to the other one and
// `incoming` the other's way to it.
import { ApiError, createLink, inviteLink, probeLink, removeLink } from "./api";
import { agoShort } from "./session/contextWatch";
import type { LinkView, PeerSender, ServerRef } from "./types";

export type LinkWayName = "outgoing" | "incoming";

export type LinkDirection = "both" | LinkWayName;

function waysOf(direction: LinkDirection | null): LinkWayName[] {
  if (direction === null) return [];
  return direction === "both" ? ["outgoing", "incoming"] : [direction];
}

export function linkDirection(link: LinkView): LinkDirection | null {
  if (link.outgoing && link.incoming) return "both";
  if (link.outgoing) return "outgoing";
  return link.incoming ? "incoming" : null;
}

export function directionLabel(direction: LinkDirection, here: string, there: string): string {
  if (direction === "both") return "Both ways";
  return direction === "outgoing" ? `${here} to ${there}` : `${there} to ${here}`;
}

export function directionOptions(here: string, there: string): { value: LinkDirection; label: string }[] {
  return (["both", "outgoing", "incoming"] as const).map((value) => ({
    value,
    label: directionLabel(value, here, there),
  }));
}

// What the direction lets the agents do.
export function directionSentence(direction: LinkDirection, here: string, there: string): string {
  if (direction === "both") return "Agents on each server can see the other’s sessions and send them messages.";
  const [from, to] = direction === "outgoing" ? [here, there] : [there, here];
  return `Agents on ${from} can see ${to}’s sessions and send them messages.`;
}

export type LinkState = "linked" | "unfinished" | "ended" | "removed";

export function linkState(link: LinkView): LinkState {
  if (link.unfinished) return "unfinished";
  if (linkDirection(link)) return "linked";
  // With no way left, the row stays only until the other server hears of the removal, or
  // after that server ended the link.
  return link.unheard ? "removed" : "ended";
}

export function linkLastUsed(link: LinkView): string | null {
  const used = [link.outgoing?.used_at, link.incoming?.used_at].filter((at): at is string => Boolean(at));
  return used.sort((a, b) => Date.parse(b) - Date.parse(a))[0] ?? null;
}

// The value of a linked server's row.
export function linkSummary(link: LinkView, now: number): string {
  switch (linkState(link)) {
    case "unfinished":
      return "Not finished";
    case "removed":
      return "Removed";
    case "ended":
      return `Ended on ${link.name}`;
    case "linked": {
      const direction = linkDirection(link);
      const ways =
        direction === "both" ? "Both ways" : direction === "outgoing" ? `To ${link.name} only` : `From ${link.name} only`;
      const used = linkLastUsed(link);
      const ago = used ? agoShort(used, now) : null;
      return ago ? `${ways} · ${ago}` : ways;
    }
  }
}

export interface DirectionSteps {
  add: LinkWayName[];
  remove: LinkWayName[];
}

// The ways to make and to remove so a link runs in `to`. Making comes first, so a failure
// leaves no less than there was.
export function directionSteps(from: LinkDirection | null, to: LinkDirection): DirectionSteps {
  const has = waysOf(from);
  const wanted = waysOf(to);
  return { add: wanted.filter((way) => !has.includes(way)), remove: has.filter((way) => !wanted.includes(way)) };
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
}

const CALLS: LinkCalls = { probe: probeLink, invite: inviteLink, create: createLink, remove: removeLink };

const ADDRESS_REFUSALS: ReadonlySet<string> = new Set(["link-unreachable", "link-wrong-server"]);

export interface UnreachedAddress {
  at: keyof LinkAddresses;
  error: ApiError;
}

// The first address of those `direction` needs that the calling server does not find the
// other one at; null with none. Any other refusal is thrown.
export async function unreachedAddress(
  here: LinkEnd,
  there: LinkEnd,
  direction: LinkDirection,
  addresses: LinkAddresses,
  calls: LinkCalls = CALLS,
): Promise<UnreachedAddress | null> {
  for (const way of waysOf(direction)) {
    const [caller, reached, at] =
      way === "outgoing" ? ([here, there, "thereAt"] as const) : ([there, here, "hereAt"] as const);
    try {
      await calls.probe(caller.host, caller.token, reached.ref, addresses[at]);
    } catch (error) {
      if (error instanceof ApiError && error.code && ADDRESS_REFUSALS.has(error.code)) return { at, error };
      throw error;
    }
  }
  return null;
}

// Makes the ways of `direction`, adding to whatever link there is. `read` says whether they
// may read conversations.
export async function makeLink(
  here: LinkEnd,
  there: LinkEnd,
  direction: LinkDirection,
  read: boolean,
  addresses: LinkAddresses,
  calls: LinkCalls = CALLS,
): Promise<void> {
  // The server that coordinates takes the way to the other one, so the other mints the key.
  const [caller, reached, address, back] =
    direction === "incoming"
      ? [there, here, addresses.hereAt, null]
      : [here, there, addresses.thereAt, direction === "both" ? addresses.hereAt : null];
  const key = await calls.invite(reached.host, reached.token, caller.ref, read);
  await calls.create(caller.host, caller.token, { server: reached.ref, address, key, back, read });
}

// Takes a link from its direction to `to`. Removing needs only `here`; `there` is the other
// server's sign-in, which making a way needs.
export async function changeDirection(
  here: LinkEnd,
  there: LinkEnd,
  from: LinkDirection,
  to: LinkDirection,
  read: boolean,
  addresses: LinkAddresses,
  calls: LinkCalls = CALLS,
): Promise<void> {
  const { add, remove } = directionSteps(from, to);
  for (const way of add) await makeLink(here, there, way, read, addresses, calls);
  for (const way of remove) {
    await calls.remove(here.host, here.token, there.ref.id, way === "outgoing" ? "out" : "in");
  }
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
