import { afterEach, describe, expect, it, vi } from "vitest";

import {
  serverRowState,
  buildHostGroups,
  buildSshRows,
  describeHost,
  formatLastUsed,
  isPageDeviceBackend,
  pageDevice,
  portForHost,
  rowKeyFor,
} from "./hostPicker";
import type { RecentHost } from "./recentHosts";
import type { TailnetPeer, TailnetSnapshot } from "./tailnet";

const peer = (name: string, ip: string, online = true, extra: Partial<TailnetPeer> = {}): TailnetPeer => ({
  name,
  dns_name: `${name}.tail1234.ts.net`,
  ip,
  online,
  os: "linux",
  is_self: false,
  ...extra,
});

const snapshot = (peers: TailnetPeer[]): TailnetSnapshot => ({ available: true, error: null, peers });
const recent = (url: string, lastUsedAt: number, name = url): RecentHost => ({ url, name, lastUsedAt });
const names = (rows: { name: string }[]) => rows.map((row) => row.name);

describe("portForHost", () => {
  it("reads an address with no port as the scheme's default port", () => {
    expect(portForHost(["alpha.ts.net"], [recent("https://alpha.ts.net", 1)])).toBe(443);
    expect(portForHost(["alpha.ts.net"], [recent("http://alpha.ts.net", 1)])).toBe(80);
  });

  it("takes a host's port from its most recent sign-in, else the default", () => {
    const recents = [recent("http://100.1.1.1:9000", 2), recent("http://100.1.1.1:8800", 1)];
    expect(portForHost(["100.1.1.1"], recents)).toBe(9000);
    expect(portForHost(["100.2.2.2"], recents)).toBe(8787);
    expect(portForHost([null, "100.1.1.1"], recents)).toBe(9000);
  });
});

describe("buildHostGroups", () => {
  const manyPeers = (): TailnetPeer[] => {
    const peers: TailnetPeer[] = [
      peer("studio", "100.83.12.4", true, { is_self: true }),
    ];
    for (let i = 1; i <= 32; i += 1) {
      peers.push(peer(`node-${i}`, `100.64.0.${i}`, true));
    }
    for (let i = 1; i <= 61; i += 1) {
      peers.push(peer(`old-${i}`, `100.65.0.${i}`, false));
    }
    return peers;
  };

  it("orders This device, Recent, Online, Offline", () => {
    const groups = buildHostGroups({
      pageHost: "100.83.12.4",
      devicePort: 8787,
      snapshot: snapshot(manyPeers()),
      recents: [recent("http://100.91.2.17:8797", 5, "gpu-box"), recent("http://100.70.8.33:8787", 4, "nus-a100-03")],
    });
    expect(groups.thisDevice?.name).toBe("studio");
    expect(names(groups.recent)).toEqual(["gpu-box", "nus-a100-03"]);
    expect(groups.recent[0].address).toBe("100.91.2.17:8797");
    expect(groups.recent[1].address).toBe("100.70.8.33");
    expect(groups.online).toHaveLength(32);
    expect(groups.offline).toHaveLength(61);
  });

  it("sorts online hosts alphabetically with natural numbers", () => {
    const groups = buildHostGroups({
      pageHost: "h",
      snapshot: snapshot([
        peer("ci-runner-10", "100.0.0.10"),
        peer("Beta", "100.0.0.3"),
        peer("ci-runner-2", "100.0.0.2"),
        peer("alpha", "100.0.0.1"),
      ]),
      recents: [],
    });
    expect(names(groups.online)).toEqual(["alpha", "Beta", "ci-runner-2", "ci-runner-10"]);
  });

  it("lists a host once, in its highest group", () => {
    const groups = buildHostGroups({
      pageHost: "100.83.12.4",
      snapshot: snapshot([
        peer("studio", "100.83.12.4", true, { is_self: true }),
        peer("gpu-box", "100.91.2.17"),
        peer("lab", "100.7.7.7", false),
      ]),
      recents: [recent("http://100.91.2.17:8787", 3, "gpu-box"), recent("http://100.83.12.4:8787", 2, "studio")],
    });
    expect(names(groups.recent)).toEqual(["gpu-box"]);
    expect(names(groups.online)).toEqual([]);
    expect(names(groups.offline)).toEqual(["lab"]);
    expect(groups.thisDevice?.name).toBe("studio");
  });

  it("folds a recent typed with the DNS name into the peer it names", () => {
    const groups = buildHostGroups({
      pageHost: "h",
      snapshot: snapshot([peer("lab", "100.7.7.7")]),
      recents: [recent("http://lab.tail1234.ts.net:8787", 1, "lab")],
    });
    expect(groups.recent).toHaveLength(1);
    expect(groups.recent[0].online).toBe("online");
    expect(groups.online).toEqual([]);
  });

  it("treats a recent that names the host serving the page as This device", () => {
    const groups = buildHostGroups({
      pageHost: "localhost",
      devicePort: 8787,
      snapshot: snapshot([peer("studio", "100.83.12.4", true, { is_self: true })]),
      recents: [recent("http://100.83.12.4:8787", 1, "studio"), recent("http://100.83.12.4:9000", 0, "studio-9000")],
    });
    expect(groups.thisDevice).toMatchObject({ name: "studio", lastUsedAt: 1 });
    expect(names(groups.recent)).toEqual(["studio-9000"]);
  });

  describe("loopback aliases of This device", () => {
    const self = () => snapshot([peer("studio", "100.83.12.4", true, { is_self: true })]);

    it("folds a recent on the same port into This device and keeps its recency there", () => {
      const groups = buildHostGroups({
        pageHost: "localhost",
        devicePort: 8797,
        snapshot: self(),
        recents: [
          recent("http://127.0.0.1:8797", 5, "studio"),
          recent("http://[::1]:8797", 7, "studio"),
          recent("http://127.0.0.1:9000", 3, "second"),
        ],
      });
      expect(groups.thisDevice).toMatchObject({ name: "studio", address: "localhost:8797", lastUsedAt: 7 });
      expect(names(groups.recent)).toEqual(["second"]);
    });

    it("also folds the page host however it is cased", () => {
      const groups = buildHostGroups({
        pageHost: "Studio.tail1234.ts.net",
        devicePort: 8787,
        snapshot: null,
        recents: [recent("http://studio.TAIL1234.ts.net:8787", 4, "studio")],
      });
      expect(groups.thisDevice?.lastUsedAt).toBe(4);
      expect(groups.recent).toEqual([]);
    });

    it("keeps loopback as its own recent when the page is served from another machine", () => {
      const groups = buildHostGroups({
        pageHost: "100.83.12.4",
        devicePort: 8787,
        snapshot: self(),
        recents: [recent("http://127.0.0.1:8787", 2, "laptop")],
      });
      expect(groups.thisDevice?.lastUsedAt).toBeNull();
      expect(names(groups.recent)).toEqual(["laptop"]);
    });

    it("maps every address of the machine to the This device row and finds it by the folded name", () => {
      const groups = buildHostGroups({
        pageHost: "localhost",
        devicePort: 8797,
        snapshot: self(),
        recents: [recent("http://127.0.0.1:8797", 5, "studio")],
        query: "127.0.0",
      });
      expect(groups.thisDevice?.name).toBe("studio");
      expect(rowKeyFor(groups, "http://127.0.0.1:8797")).toBe("localhost:8797");
      expect(rowKeyFor(groups, "http://100.83.12.4:8797")).toBe("localhost:8797");
      expect(rowKeyFor(groups, "http://localhost:8797")).toBe("localhost:8797");
      expect(rowKeyFor(groups, "http://127.0.0.1:9000")).toBe("127.0.0.1:9000");
    });

    it("does not alias loopback to This device from another machine", () => {
      const groups = buildHostGroups({ pageHost: "100.83.12.4", devicePort: 8787, snapshot: self(), recents: [] });
      expect(rowKeyFor(groups, "http://127.0.0.1:8787")).toBe("127.0.0.1:8787");
      expect(rowKeyFor(groups, "http://100.83.12.4:8787")).toBe("100.83.12.4:8787");
    });

    it("leaves a different port in Recent", () => {
      const groups = buildHostGroups({
        pageHost: "localhost",
        devicePort: 8797,
        snapshot: self(),
        recents: [recent("http://localhost:8787", 2, "other-backend")],
      });
      expect(groups.thisDevice?.lastUsedAt).toBeNull();
      expect(names(groups.recent)).toEqual(["other-backend"]);
    });
  });

  describe("with a signed-in backend's snapshot", () => {
    // Page served from laptop L, signed in to backend S: the snapshot is S's view, so `is_self` is S.
    const backendView = () =>
      snapshot([
        peer("server-s", "100.64.0.9", true, { is_self: true }),
        peer("laptop-l", "100.64.0.2", true),
        peer("box", "100.64.0.5", true),
      ]);

    it("names This device after the peer that serves the page and keeps the backend listed", () => {
      const groups = buildHostGroups({
        pageHost: "100.64.0.2",
        devicePort: 8787,
        snapshot: backendView(),
        selfIsPageHost: false,
        recents: [recent("http://100.64.0.9:8787", 1, "server-s")],
      });
      expect(groups.thisDevice).toMatchObject({ name: "laptop-l", url: "http://100.64.0.2:8787" });
      expect(names(groups.recent)).toEqual(["server-s"]);
      expect(names(groups.online)).toEqual(["box"]);
    });

    it("lists the backend under Online when it was never signed in to from here", () => {
      const groups = buildHostGroups({
        pageHost: "100.64.0.2",
        snapshot: backendView(),
        selfIsPageHost: false,
        recents: [],
      });
      expect(names(groups.online)).toEqual(["box", "server-s"]);
    });

    it("falls back to the page host when the backend's tailnet does not list it", () => {
      const groups = buildHostGroups({
        pageHost: "localhost",
        snapshot: backendView(),
        selfIsPageHost: false,
        recents: [],
      });
      expect(groups.thisDevice).toMatchObject({ name: "localhost" });
      expect(names(groups.online)).toEqual(["box", "laptop-l", "server-s"]);
    });
  });

  it("lists a peer once when its recent is an https address on the default port", () => {
    const groups = buildHostGroups({
      pageHost: "h",
      snapshot: snapshot([peer("alpha", "100.1.1.2")]),
      recents: [recent("https://alpha.tail1234.ts.net", 1, "alpha")],
    });
    expect(names(groups.recent)).toEqual(["alpha"]);
    expect(groups.recent[0].address).toBe("alpha.tail1234.ts.net");
    expect(groups.online).toEqual([]);
  });

  it("keeps a recent host in Recent even when the tailnet says it is offline", () => {
    const groups = buildHostGroups({
      pageHost: "h",
      snapshot: snapshot([peer("lab", "100.7.7.7", false)]),
      recents: [recent("http://100.7.7.7:8787", 1, "lab")],
    });
    expect(groups.recent[0].online).toBe("offline");
    expect(groups.offline).toEqual([]);
  });

  it("marks recents the tailnet does not list as unknown", () => {
    const groups = buildHostGroups({
      pageHost: "h",
      snapshot: snapshot([]),
      recents: [recent("http://10.0.4.12:9000", 1, "10.0.4.12")],
    });
    expect(groups.recent[0].online).toBe("unknown");
    expect(groups.recent[0].address).toBe("10.0.4.12:9000");
  });

  it("points a peer at the port of its most recent sign-in", () => {
    const groups = buildHostGroups({
      pageHost: "h",
      snapshot: snapshot([peer("gpu-box", "100.91.2.17")]),
      recents: [recent("http://gpu-box.tail1234.ts.net:8797", 1, "gpu-box")],
    });
    expect(groups.online).toEqual([]);
    expect(groups.recent).toHaveLength(1);
  });

  it("uses the deployment port for This device", () => {
    const groups = buildHostGroups({ pageHost: "studio.local", devicePort: 8797, snapshot: null, recents: [] });
    expect(groups.thisDevice?.url).toBe("http://studio.local:8797");
    expect(groups.thisDevice?.address).toBe("studio.local:8797");
    expect(groups.thisDevice?.name).toBe("studio.local");
  });

  it("works without tailscale", () => {
    const groups = buildHostGroups({
      pageHost: "localhost",
      snapshot: { available: false, error: "no tailscale", peers: [] },
      recents: [recent("http://10.0.4.12:9000", 1)],
    });
    expect(groups.online).toEqual([]);
    expect(groups.offline).toEqual([]);
    expect(names(groups.recent)).toEqual(["http://10.0.4.12:9000"]);
  });

  it("searches name, DNS name, address and OS, and expands nothing itself", () => {
    const peers = [
      peer("gpu-box", "100.91.2.17", true, { os: "linux" }),
      peer("macbook", "100.5.5.5", false, { os: "macOS", dns_name: "macbook.example.ts.net" }),
      peer("ipad", "100.6.6.6", true, { os: "iOS" }),
    ];
    const run = (query: string) =>
      buildHostGroups({ pageHost: "h", snapshot: snapshot(peers), recents: [], query });
    expect(names(run("gpu").online)).toEqual(["gpu-box"]);
    expect(names(run("100.5").offline)).toEqual(["macbook"]);
    expect(names(run("macos").offline)).toEqual(["macbook"]);
    expect(names(run("example.ts.net").offline)).toEqual(["macbook"]);
    expect(names(run("ios ipad").online)).toEqual(["ipad"]);
    expect(run("zzz").online).toEqual([]);
    expect(run("zzz").thisDevice).toBeNull();
  });
});

describe("buildSshRows", () => {
  const targets = [
    { id: "a", name: "gpu-ssh", auth: "password" as const, connected: false, supported_backends: ["claude_code", "codex"] },
    { id: "b", name: "key-ssh", auth: "key" as const, supported_backends: ["codex"] },
  ];

  it("reads password targets as online only once connected", () => {
    const rows = buildSshRows(targets);
    expect(rows[0]).toMatchObject({ key: "ssh:a", online: "offline" });
    expect(rows[1]).toMatchObject({ key: "ssh:b", online: "online" });
    expect(buildSshRows([{ ...targets[0], connected: true }])[0].online).toBe("online");
  });

  it("filters by query", () => {
    expect(names(buildSshRows(targets, "key"))).toEqual(["key-ssh"]);
  });
});

describe("formatLastUsed", () => {
  const now = new Date(2026, 10, 25, 12).getTime();
  const at = (day: number, hour = 9) => new Date(2026, 10, day, hour).getTime();

  it("names today and yesterday", () => {
    expect(formatLastUsed(at(25, 8), now)).toBe("Today");
    expect(formatLastUsed(at(24, 23), now)).toBe("Yesterday");
  });

  it("uses a weekday within the week and a date after", () => {
    expect(formatLastUsed(at(23), now)).toBe("Mon");
    expect(formatLastUsed(at(3), now)).toBe("Nov 3");
  });
});

describe("isPageDeviceBackend", () => {
  it("is true for the page's own host name, however cased", () => {
    expect(isPageDeviceBackend("http://100.83.12.4:8787", "100.83.12.4")).toBe(true);
    expect(isPageDeviceBackend("http://Studio.tail1234.ts.net:8797", "studio.TAIL1234.ts.net")).toBe(true);
  });

  it("treats loopback on both sides as one machine", () => {
    expect(isPageDeviceBackend("http://127.0.0.1:8797", "localhost")).toBe(true);
    expect(isPageDeviceBackend("http://[::1]:8797", "127.0.0.1")).toBe(true);
  });

  it("is false for another machine, and for loopback from a remote page", () => {
    expect(isPageDeviceBackend("http://100.64.0.9:8787", "100.64.0.2")).toBe(false);
    expect(isPageDeviceBackend("http://127.0.0.1:8787", "100.64.0.2")).toBe(false);
    expect(isPageDeviceBackend("not a url", "localhost")).toBe(false);
  });
});

describe("pageDevice", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("reads the page host and scheme with the deployment port", () => {
    vi.stubEnv("NEXT_PUBLIC_BACKEND_PORT", "8797");
    vi.stubGlobal("window", { location: { hostname: "studio.tail1234.ts.net", protocol: "https:" } });
    expect(pageDevice()).toEqual({ pageHost: "studio.tail1234.ts.net", protocol: "https", devicePort: 8797 });
  });

  it("reads as localhost over http without a page", () => {
    vi.stubEnv("NEXT_PUBLIC_BACKEND_PORT", undefined);
    expect(pageDevice()).toEqual({ pageHost: "localhost", protocol: "http", devicePort: 8787 });
  });
});

describe("describeHost", () => {
  it("prefers the SSH target, then the sign-in name", () => {
    const recents = [recent("http://100.83.12.4:8787", 1, "studio")];
    expect(describeHost("http://100.83.12.4:8787", { targetName: "gpu-ssh", recents })).toBe("gpu-ssh");
    expect(describeHost("http://100.83.12.4:8787", { recents })).toBe("studio");
  });

  it("falls back to the hostname", () => {
    expect(describeHost("http://localhost:8787")).toBe("Local");
    expect(describeHost("http://127.0.0.1:8787")).toBe("Local");
    expect(describeHost("http://100.83.12.4:8787")).toBe("100.83.12.4");
    expect(describeHost("http://studio.tail1234.ts.net:8787")).toBe("studio");
  });
});

describe("buildHostGroups with saved servers", () => {
  const peers = [peer("studio", "100.83.12.4", true, { is_self: true }), peer("alpha", "100.64.0.1"), peer("beta", "100.64.0.2", false)];
  const groups = (saved: { key: string; name: string; url: string }[], recents: RecentHost[] = [], query = "") =>
    buildHostGroups({ pageHost: "100.83.12.4", snapshot: snapshot(peers), recents, saved, query });

  it("lists them as their own group, which no other group repeats", () => {
    const built = groups(
      [{ key: "k1", name: "alpha-box", url: "http://100.64.0.1:8787" }],
      [recent("http://alpha.tail1234.ts.net:8787", 2), recent("http://elsewhere:8787", 1)],
    );

    expect(built.saved).toMatchObject([{ name: "alpha-box", serverKey: "k1", online: "online" }]);
    expect(names(built.recent)).toEqual(["http://elsewhere:8787"]);
    expect(names(built.online)).toEqual([]);
    expect(names(built.offline)).toEqual(["beta"]);
  });

  it("stands for This device where it is this machine's server", () => {
    const built = groups([{ key: "k1", name: "studio-mac", url: "http://studio:8787" }], [recent("http://studio:8787", 1)]);

    expect(built.thisDevice).toBeNull();
    expect(names(built.saved)).toEqual(["studio-mac"]);
    expect(built.recent).toEqual([]);
  });

  it("keeps This device beside a server on another port of it", () => {
    const built = groups([{ key: "k1", name: "second", url: "http://100.83.12.4:9000" }]);

    expect(built.thisDevice?.name).toBe("studio");
    expect(names(built.saved)).toEqual(["second"]);
  });

  it("is searched with the rest", () => {
    const built = groups([{ key: "k1", name: "alpha-box", url: "http://100.64.0.1:8787" }], [], "beta");

    expect(built.saved).toEqual([]);
    expect(names(built.offline)).toEqual(["beta"]);
  });
});

describe("a saved server's row", () => {
  it("asks for the sign-in that ran out, whatever the server does", () => {
    expect(serverRowState(false, "unreachable", "online")).toEqual({ lamp: "unknown", note: null, press: "sign-in" });
  });

  it("switches to one that answers", () => {
    expect(serverRowState(true, "reachable", "unknown")).toEqual({ lamp: "online", note: null, press: "switch" });
  });

  it("shows what the tailnet saw until it has been asked", () => {
    expect(serverRowState(true, "checking", "online").lamp).toBe("online");
    expect(serverRowState(true, undefined, "unknown").lamp).toBe("unknown");
  });

  it("says in a word why one cannot be reached", () => {
    expect(serverRowState(true, "unreachable", "online")).toEqual({ lamp: "offline", note: "Unreachable", press: "explain" });
    expect(serverRowState(true, "needs-https", "online")).toEqual({ lamp: "offline", note: "Needs https", press: "explain" });
  });
});

describe("a found machine's address", () => {
  const snapshot = {
    available: true,
    error: null,
    peers: [
      { name: "nas", dns_name: "nas.tail1.ts.net", ip: "100.92.1.9", online: true, os: "linux", is_self: false },
      { name: "bare", dns_name: null, ip: "100.92.1.10", online: true, os: null, is_self: false },
    ],
  };
  const urls = (protocol: "http" | "https") =>
    buildHostGroups({ pageHost: "localhost", protocol, snapshot, recents: [] }).online.map((row) => row.url);

  it("is its tailnet name on an https page, which a certificate can name", () => {
    expect(urls("https")).toEqual(["https://100.92.1.10:8787", "https://nas.tail1.ts.net:8787"]);
    expect(buildHostGroups({ pageHost: "localhost", protocol: "https", snapshot, recents: [], query: "100.92.1.9" }).online).toHaveLength(1);
  });

  it("is its address on an http page", () => {
    expect(urls("http")).toEqual(["http://100.92.1.10:8787", "http://100.92.1.9:8787"]);
  });
});
