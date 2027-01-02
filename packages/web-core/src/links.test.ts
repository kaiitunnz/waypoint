import { describe, expect, it } from "vitest";

import { ApiError } from "./api";
import {
  draftWays,
  linkAgo,
  linkCandidate,
  type LinkCalls,
  type LinkEnd,
  LinkNameTaken,
  linkNotice,
  linkRow,
  linkState,
  linkWayView,
  makeLink,
  NEW_LINK_DRAFT,
  parsePeerSender,
  peerMessageBody,
  peerSenderAddress,
  peerSenderLabel,
  removeLinkWays,
  setLinkGrant,
  unreachedAddress,
  unreachedSentence,
} from "./links";
import type { LinkView } from "./types";

const NOW = Date.parse("2027-01-02T12:00:00Z");
const ago = (minutes: number) => new Date(NOW - minutes * 60_000).toISOString();

function link(parts: Partial<LinkView> = {}): LinkView {
  return {
    server_id: "bbbbbbbb",
    name: "build-box",
    outgoing: null,
    incoming: null,
    ended_at: null,
    unfinished: false,
    unheard: false,
    waiting: 0,
    ...parts,
  };
}

const way = (used: string | null = null) => ({ read: true, reopen: true, since: ago(600), used_at: used });
const out = (used: string | null = null) => ({ ...way(used), address: "http://100.84.3.19:8787" });

describe("a link's row", () => {
  it("says which ways and when last used", () => {
    expect(linkRow(link({ outgoing: out(ago(5)), incoming: way(ago(120)) }), NOW)).toEqual({
      icon: "both",
      text: "Both ways",
      time: "5 min ago",
      needsYou: false,
    });
    expect(linkRow(link({ outgoing: out() }), NOW)).toMatchObject({ icon: "out", text: "To build-box only", time: "Never used" });
    expect(linkRow(link({ incoming: way(ago(4320)) }), NOW)).toMatchObject({
      icon: "in",
      text: "From build-box only",
      time: "3 days ago",
    });
  });

  it("says what is left of a link that does not work", () => {
    expect(linkState(link({ ended_at: ago(1) }))).toBe("ended");
    expect(linkRow(link({ ended_at: ago(1) }), NOW)).toEqual({ icon: "broken", text: "Link ended", time: null, needsYou: false });
    expect(linkRow(link({ unheard: true }), NOW).text).toBe("Removal pending");
    expect(linkRow(link({ unfinished: true }), NOW)).toMatchObject({ text: "Link unfinished", needsYou: true });
  });

  it("keeps showing a way that is left while its other end is unheard", () => {
    expect(linkRow(link({ outgoing: out(), unheard: true }), NOW).text).toBe("To build-box only");
  });

  it("says in one sentence why a link does not work", () => {
    expect(linkNotice(link({ outgoing: out() }), "studio-mac")).toBeNull();
    expect(linkNotice(link({ unfinished: true }), "studio-mac")).toBe("build-box stopped responding during setup.");
    expect(linkNotice(link({ unheard: true }), "studio-mac")).toBe(
      "The link ended on studio-mac. build-box will be told when it answers.",
    );
    expect(linkNotice(link({ ended_at: ago(1) }), "studio-mac")).toBe("build-box ended the link with studio-mac.");
  });

  it("counts the time since in words", () => {
    expect(linkAgo(ago(0), NOW)).toBe("just now");
    expect(linkAgo(ago(180), NOW)).toBe("3 h ago");
    expect(linkAgo(ago(1440), NOW)).toBe("1 day ago");
    expect(linkAgo(ago(20160), NOW)).toBe("2 weeks ago");
    expect(linkAgo("never", NOW)).toBeNull();
  });
});

describe("a way of a link", () => {
  const both = link({ outgoing: out(), incoming: { ...way(), read: false } });

  it("can be changed wherever the server it reaches can be told", () => {
    expect(linkWayView(both, "outgoing", true)).toEqual({ on: true, read: true, reopen: true, switchable: true, grantable: true });
    expect(linkWayView(both, "incoming", true)).toMatchObject({ read: false, reopen: true, grantable: true });
  });

  it("can only be turned off, and this server's own grants changed, without the other sign-in", () => {
    expect(linkWayView(both, "outgoing", false)).toMatchObject({ switchable: true, grantable: false });
    expect(linkWayView(both, "incoming", false)).toMatchObject({ switchable: true, grantable: true });
    expect(linkWayView(link({ outgoing: out() }), "incoming", false)).toEqual({
      on: false,
      read: false,
      reopen: false,
      switchable: false,
      grantable: false,
    });
    expect(linkWayView(link({ outgoing: out() }), "incoming", true).switchable).toBe(true);
  });
});

describe("a server to link with", () => {
  const server = { id: "bbbbbbbb", token: "b" };
  const health = { id: "bbbbbbbb", links: true };

  it("is ready once it says it knows links and the app is signed in", () => {
    expect(linkCandidate(server, health, [])).toBe("ready");
    expect(linkCandidate({ ...server, token: "" }, health, [])).toBe("signin");
    expect(linkCandidate(server, undefined, [])).toBe("checking");
    // One that does not answer this device is tried when linking.
    expect(linkCandidate(server, null, [])).toBe("ready");
  });

  it("needs an update where it knows no links, signed in or not", () => {
    expect(linkCandidate(server, { id: "bbbbbbbb", links: false }, [])).toBe("update");
    expect(linkCandidate({ id: null, token: "" }, { id: null, links: false }, [])).toBe("update");
    expect(linkCandidate({ id: null, token: "t" }, null, [])).toBe("update");
  });

  it("is already linked while a link with it works or is being made", () => {
    expect(linkCandidate(server, health, [link({ outgoing: out() })])).toBe("linked");
    expect(linkCandidate(server, health, [link({ unfinished: true })])).toBe("linked");
    expect(linkCandidate(server, health, [link({ ended_at: ago(1) })])).toBe("ready");
  });
});

describe("an address that does not work", () => {
  it("is said for what went wrong", () => {
    const said = (code: "link-unreachable" | "link-untrusted" | "link-wrong-server") =>
      unreachedSentence(new ApiError("x", 409, null, { code }), "build-box", "studio-mac");
    expect(said("link-unreachable")).toBe("build-box got no answer at this address.");
    expect(said("link-untrusted")).toBe("build-box does not trust the certificate at this address.");
    expect(said("link-wrong-server")).toBe("This address is not studio-mac.");
  });
});

describe("the mark", () => {
  const sender = { server_id: "aaaaaaaa", server_name: "studio-mac", session_id: "claude_code-1", session_title: "Release lead" };

  it("names the session at its server, with the address to answer", () => {
    expect(peerSenderLabel(sender)).toBe("Release lead @ studio-mac");
    expect(peerSenderAddress(sender)).toBe("claude_code-1@studio-mac");
    expect(peerSenderLabel({ ...sender, session_title: null })).toBe("A session @ studio-mac");
  });

  it("names the server alone where no session sent it", () => {
    const bare = { ...sender, session_id: null, session_title: null };
    expect(peerSenderLabel(bare)).toBe("studio-mac");
    expect(peerSenderAddress(bare)).toBeNull();
  });

  it("says who sent it in place of the header line, and leaves the message as it was", () => {
    expect(peerMessageBody("[wp-msg from=claude_code-1@studio-mac reply-to=claude_code-1@studio-mac]\nhello\n> [wp-msg quoted]"))
      .toBe("hello\n> [wp-msg quoted]");
    expect(peerMessageBody("[wp-msg from=@studio-mac]\n[brackets] stay")).toBe("[brackets] stay");
    expect(peerMessageBody("no header")).toBe("no header");
  });

  it("reads a sender off an event and nothing else", () => {
    expect(parsePeerSender(sender)).toEqual(sender);
    expect(parsePeerSender({ server_name: "studio-mac" })).toBeNull();
    expect(parsePeerSender("studio-mac")).toBeNull();
    expect(parsePeerSender(undefined)).toBeNull();
  });
});

const STUDIO: LinkEnd = { host: "studio", token: "s", ref: { id: "aaaaaaaa", name: "studio-mac" } };
const BUILD: LinkEnd = { host: "build", token: "b", ref: { id: "bbbbbbbb", name: "build-box" } };
const ADDRESSES = { thereAt: "http://build:1", hereAt: "http://studio:1" };
const ALL = { read: true, reopen: true };

// `refuse` is what a call throws, by its name and the server asked.
function recorder(refuse: Record<string, ApiError> = {}) {
  const calls: unknown[][] = [];
  const call = (name: string, host: string, ...rest: unknown[]) => {
    calls.push([name, host, ...rest]);
    const refusal = refuse[`${name} ${host}`];
    if (refusal) throw refusal;
  };
  const api: LinkCalls = {
    probe: async (host, _token, server, address) => call("probe", host, server.name, address),
    invite: async (host, _token, server, grants) => {
      call("invite", host, server.name, grants);
      return `key-of-${host}`;
    },
    create: async (host, _token, body) => {
      const { server, address, key, back, read, reopen } = body;
      call("create", host, server.name, address, key, back, { read, reopen });
      return link();
    },
    remove: async (host, _token, serverId, which) => call("remove", host, serverId, which),
    update: async (host, _token, serverId, change) => {
      call("update", host, serverId, change);
      return link();
    },
    check: async (host) => {
      call("check", host);
      return { server: STUDIO.ref, links: [] };
    },
  };
  return { calls, api };
}

const refusal = (code: "link-unreachable" | "link-untrusted" | "link-name-taken") => new ApiError("refused", 409, null, { code });

describe("making a link", () => {
  it("starts with both ways allowing everything, and keeps a way's choices while it is off", () => {
    expect(draftWays(NEW_LINK_DRAFT)).toEqual({ outgoing: ALL, incoming: ALL });
    const draft = { ...NEW_LINK_DRAFT, incoming: { on: false, read: false, reopen: true } };
    expect(draftWays(draft)).toEqual({ outgoing: ALL });
    expect(draftWays({ ...draft, incoming: { ...draft.incoming, on: true } }).incoming).toEqual({ read: false, reopen: true });
  });

  it("takes the other server's key, and asks for the way back with it", async () => {
    const { calls, api } = recorder();
    await makeLink(STUDIO, BUILD, { outgoing: { read: false, reopen: true }, incoming: { read: true, reopen: false } }, ADDRESSES, api);
    expect(calls).toEqual([
      ["invite", "build", "studio-mac", { read: false, reopen: true }],
      ["create", "studio", "build-box", "http://build:1", "key-of-build", "http://studio:1", { read: true, reopen: false }],
    ]);
  });

  it("asks for no way back for one way out", async () => {
    const { calls, api } = recorder();
    await makeLink(STUDIO, BUILD, { outgoing: ALL }, ADDRESSES, api);
    expect(calls[1]).toEqual(["create", "studio", "build-box", "http://build:1", "key-of-build", null, ALL]);
  });

  it("swaps the two servers for the way to this one alone", async () => {
    const { calls, api } = recorder();
    await makeLink(STUDIO, BUILD, { incoming: { read: false, reopen: false } }, ADDRESSES, api);
    expect(calls).toEqual([
      ["invite", "studio", "build-box", { read: false, reopen: false }],
      ["create", "build", "studio-mac", "http://studio:1", "key-of-studio", null, ALL],
    ]);
  });

  it("checks one way after the other and says how far it is", async () => {
    const { calls, api } = recorder();
    const steps: string[] = [];
    expect(
      await unreachedAddress(STUDIO, BUILD, ["incoming", "outgoing"], ADDRESSES, (name, step) => steps.push(`${name} ${step}`), api),
    ).toBeNull();
    expect(steps).toEqual(["outgoing checking", "outgoing reached", "incoming checking", "incoming reached"]);
    expect(calls).toEqual([
      ["probe", "studio", "build-box", "http://build:1"],
      ["probe", "build", "studio-mac", "http://studio:1"],
    ]);
  });

  it("names the way and the address a server cannot reach the other at", async () => {
    const away = refusal("link-unreachable");
    const { api } = recorder({ "probe build": away });
    expect(await unreachedAddress(STUDIO, BUILD, ["outgoing", "incoming"], ADDRESSES, undefined, api)).toEqual({
      way: "incoming",
      address: "http://studio:1",
      error: away,
    });
    expect(await unreachedAddress(STUDIO, BUILD, ["outgoing"], ADDRESSES, undefined, api)).toBeNull();
    const untrusted = recorder({ "probe studio": refusal("link-untrusted") });
    expect(await unreachedAddress(STUDIO, BUILD, ["outgoing"], ADDRESSES, undefined, untrusted.api)).toMatchObject({
      way: "outgoing",
    });
  });

  it("says whose name was refused", async () => {
    const refused = async (at: string, run: (api: LinkCalls) => Promise<unknown>) => {
      const error = refusal("link-name-taken");
      const caught = await run(recorder({ [at]: error }).api).then(
        () => null,
        (thrown: unknown) => thrown,
      );
      expect(caught).toBeInstanceOf(LinkNameTaken);
      return (caught as LinkNameTaken).end;
    };
    const probe = (api: LinkCalls) => unreachedAddress(STUDIO, BUILD, ["outgoing", "incoming"], ADDRESSES, undefined, api);
    const make = (api: LinkCalls) => makeLink(STUDIO, BUILD, { outgoing: ALL }, ADDRESSES, api);
    expect(await refused("probe studio", probe)).toBe("there");
    expect(await refused("probe build", probe)).toBe("here");
    expect(await refused("invite build", make)).toBe("here");
    expect(await refused("create studio", make)).toBe("there");
  });
});

describe("changing a link", () => {
  it("ends a way on this server alone", async () => {
    const { calls, api } = recorder();
    await removeLinkWays(STUDIO, "bbbbbbbb", "outgoing", api);
    await removeLinkWays(STUDIO, "bbbbbbbb", "incoming", api);
    await removeLinkWays(STUDIO, "bbbbbbbb", "both", api);
    expect(calls.map((call) => call[3])).toEqual(["out", "in", "both"]);
  });

  it("changes what a way allows on the server it reaches", async () => {
    const { calls, api } = recorder();
    await setLinkGrant(STUDIO, BUILD, "bbbbbbbb", "incoming", { read: false }, api);
    await setLinkGrant(STUDIO, BUILD, "bbbbbbbb", "outgoing", { reopen: false }, api);
    expect(calls).toEqual([
      ["update", "studio", "bbbbbbbb", { read: false }],
      ["update", "build", "aaaaaaaa", { reopen: false }],
      ["check", "studio"],
    ]);
    await expect(setLinkGrant(STUDIO, null, "bbbbbbbb", "outgoing", { read: true }, api)).rejects.toThrow("Sign in");
  });
});
