import { describe, expect, it } from "vitest";

import { ApiError } from "./api";
import {
  changeDirection,
  directionLabel,
  directionSentence,
  directionSteps,
  linkDirection,
  type LinkCalls,
  type LinkEnd,
  linkState,
  linkSummary,
  makeLink,
  parsePeerSender,
  peerSenderAddress,
  peerSenderLabel,
  unreachedAddress,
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

const way = (used: string | null = null) => ({ read: true, since: ago(600), used_at: used });
const out = (used: string | null = null) => ({ ...way(used), address: "http://100.84.3.19:8787" });

describe("a link's words", () => {
  it("names the ways by the servers", () => {
    expect(directionLabel("both", "studio-mac", "build-box")).toBe("Both ways");
    expect(directionLabel("outgoing", "studio-mac", "build-box")).toBe("studio-mac to build-box");
    expect(directionLabel("incoming", "studio-mac", "build-box")).toBe("build-box to studio-mac");
  });

  it("follows the direction in its sentence", () => {
    expect(directionSentence("both", "studio-mac", "build-box")).toBe(
      "Agents on each server can see the other’s sessions and send them messages.",
    );
    expect(directionSentence("outgoing", "studio-mac", "build-box")).toBe(
      "Agents on studio-mac can see build-box’s sessions and send them messages.",
    );
    expect(directionSentence("incoming", "studio-mac", "build-box")).toBe(
      "Agents on build-box can see studio-mac’s sessions and send them messages.",
    );
  });

  it("reads the direction off the ways", () => {
    expect(linkDirection(link({ outgoing: out(), incoming: way() }))).toBe("both");
    expect(linkDirection(link({ outgoing: out() }))).toBe("outgoing");
    expect(linkDirection(link({ incoming: way() }))).toBe("incoming");
    expect(linkDirection(link())).toBeNull();
  });

  it("says which way and when last used", () => {
    expect(linkSummary(link({ outgoing: out(ago(5)), incoming: way(ago(120)) }), NOW)).toBe("Both ways · 5m ago");
    expect(linkSummary(link({ outgoing: out() }), NOW)).toBe("To build-box only");
    expect(linkSummary(link({ incoming: way(ago(2880)) }), NOW)).toBe("From build-box only · 2d ago");
  });

  it("says what is left of a link with no way", () => {
    expect(linkState(link({ ended_at: ago(1) }))).toBe("ended");
    expect(linkSummary(link({ ended_at: ago(1) }), NOW)).toBe("Ended on build-box");
    expect(linkSummary(link({ unheard: true }), NOW)).toBe("Removed");
    expect(linkSummary(link({ unfinished: true }), NOW)).toBe("Not finished");
  });

  it("keeps showing a way that is left while its other end is unheard", () => {
    expect(linkSummary(link({ outgoing: out(), unheard: true }), NOW)).toBe("To build-box only");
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

function recorder(refuse: Record<string, ApiError> = {}) {
  const calls: unknown[][] = [];
  const api: LinkCalls = {
    probe: async (host, _token, server, address) => {
      calls.push(["probe", host, server.name, address]);
      if (refuse[address]) throw refuse[address];
    },
    invite: async (host, _token, server, read) => {
      calls.push(["invite", host, server.name, read]);
      return `key-of-${host}`;
    },
    create: async (host, _token, body) => {
      calls.push(["create", host, body.server.name, body.address, body.key, body.back, body.read]);
      return link();
    },
    remove: async (host, _token, serverId, which) => {
      calls.push(["remove", host, serverId, which]);
    },
  };
  return { calls, api };
}

describe("making and changing a link", () => {
  it("takes the other server's key, and asks for the way back with it", async () => {
    const { calls, api } = recorder();
    await makeLink(STUDIO, BUILD, "both", true, ADDRESSES, api);
    expect(calls).toEqual([
      ["invite", "build", "studio-mac", true],
      ["create", "studio", "build-box", "http://build:1", "key-of-build", "http://studio:1", true],
    ]);
  });

  it("swaps the two servers for the way to this one alone", async () => {
    const { calls, api } = recorder();
    await makeLink(STUDIO, BUILD, "incoming", false, ADDRESSES, api);
    expect(calls).toEqual([
      ["invite", "studio", "build-box", false],
      ["create", "build", "studio-mac", "http://studio:1", "key-of-studio", null, false],
    ]);
  });

  it("makes before it removes", async () => {
    expect(directionSteps("outgoing", "incoming")).toEqual({ add: ["incoming"], remove: ["outgoing"] });
    expect(directionSteps("both", "outgoing")).toEqual({ add: [], remove: ["incoming"] });
    expect(directionSteps(null, "both")).toEqual({ add: ["outgoing", "incoming"], remove: [] });

    const { calls, api } = recorder();
    await changeDirection(STUDIO, BUILD, "outgoing", "incoming", true, ADDRESSES, api);
    expect(calls.map((call) => call[0])).toEqual(["invite", "create", "remove"]);
    expect(calls[2]).toEqual(["remove", "studio", "bbbbbbbb", "out"]);
  });

  it("names the address a server cannot reach the other at", async () => {
    const away = new ApiError("build-box cannot reach studio-mac at http://studio:1", 409, null, {
      code: "link-unreachable",
    });
    const { calls, api } = recorder({ "http://studio:1": away });
    expect(await unreachedAddress(STUDIO, BUILD, "both", ADDRESSES, api)).toEqual({ at: "hereAt", error: away });
    expect(calls).toEqual([
      ["probe", "studio", "build-box", "http://build:1"],
      ["probe", "build", "studio-mac", "http://studio:1"],
    ]);
    expect(await unreachedAddress(STUDIO, BUILD, "outgoing", ADDRESSES, api)).toBeNull();
  });

  it("throws any other refusal of a probe", async () => {
    const taken = new ApiError("Rename one first", 409, null, { code: "link-name-taken" });
    const { api } = recorder({ "http://build:1": taken });
    await expect(unreachedAddress(STUDIO, BUILD, "both", ADDRESSES, api)).rejects.toBe(taken);
  });
});
