"use client";

// The app's hold on web-core's server store: which server this tab shows and with what sign-in.

import { useSyncExternalStore } from "react";

import { fetchServerInfo, login, onTokenRefused, signOutToken } from "@waypoint/web-core/api";
import { serverStore, type SavedServer, type ServersSnapshot } from "@waypoint/web-core/servers";
import { readSavedHost } from "@waypoint/web-core/store";

export interface AuthState {
  // False until the browser has been read; the server render and hydration show nothing.
  ready: boolean;
  // The backend URL, port included, and the sign-in to it; no token shows the sign-in screen.
  host: string;
  token: string;
  // A line the sign-in screen shows: why the person is signed out.
  notice: string;
  // The server this tab showed has left the list.
  gone: boolean;
  servers: SavedServer[];
  // The saved server on screen, its sign-in run out or not.
  current: SavedServer | null;
  // The entries the tab's lists leave out.
  hidden: readonly string[];
}

// A sign-in that gets no answer fails after this long.
const CONNECT_TIMEOUT_MS = 15_000;

const SERVER_STATE: AuthState = { ready: false, host: "", token: "", notice: "", gone: false, servers: [], current: null, hidden: [] };

let cached: { from: ServersSnapshot; state: AuthState } | null = null;

onTokenRefused((token, url) => serverStore.refused(token, url));

function notice(snapshot: ServersSnapshot): string {
  if (snapshot.gone) return "Signed out.";
  return snapshot.current && !snapshot.token ? "Session expired. Log in again." : "";
}

function getSnapshot(): AuthState {
  const snapshot = serverStore.getSnapshot();
  if (cached?.from !== snapshot) {
    cached = {
      from: snapshot,
      state: {
        ready: true,
        host: snapshot.host || readSavedHost(),
        token: snapshot.token,
        notice: notice(snapshot),
        gone: snapshot.gone,
        servers: snapshot.servers,
        current: snapshot.current,
        hidden: snapshot.hidden,
      },
    };
  }
  return cached.state;
}

interface ConnectServer {
  url: string;
  password: string;
  // What the picker called it.
  name: string;
  // The name the person asks it to have.
  typed: string;
  // Aborted once the person has left the form.
  left: AbortSignal;
}

// Signs in to the server at `url` and shows it. Where the person has left by then, the sign-in just
// made is ended and nothing moves.
export async function connectServer({ url, password, name, typed, left }: ConnectServer): Promise<void> {
  const signal = AbortSignal.timeout(CONNECT_TIMEOUT_MS);
  const token = await login(url, password, signal);
  // Where this read fails, the app makes it again once it shows the server.
  const info = await fetchServerInfo(url, token, signal).catch(() => null);
  if (left.aborted) {
    void signOutToken(url, token);
    return;
  }
  serverStore.signedIn({ url, token, info, name, typed });
}

// The saved server as it stands now, for a caller that has waited since it rendered.
export function savedServer(key: string): SavedServer | undefined {
  return serverStore.getSnapshot().servers.find((server) => server.key === key);
}

export function switchServer(key: string) {
  serverStore.switchTo(key);
}

// Shows `key` in this tab and its server alone in the tab's lists.
export function showOnlyServer(key: string) {
  serverStore.showOnly(key);
}

export function setServerListed(key: string, listed: boolean) {
  serverStore.setListed(key, listed);
}

export function listAllServers() {
  serverStore.listAll();
}

export function signOutServer(key: string) {
  const ended = serverStore.signOut(key);
  if (ended?.token) void signOutToken(ended.url, ended.token);
}

export function useAuth(): AuthState {
  return useSyncExternalStore(serverStore.subscribe, getSnapshot, () => SERVER_STATE);
}
