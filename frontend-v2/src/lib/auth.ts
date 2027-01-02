"use client";

// The app's hold on web-core's server store: which server this tab shows and with what sign-in.

import { useSyncExternalStore } from "react";

import { onTokenRefused, signOutToken } from "@waypoint/web-core/api";
import { describeHost } from "@waypoint/web-core/hostPicker";
import { sameOrigin, serverStore, type SavedServer, type ServersSnapshot } from "@waypoint/web-core/servers";
import { readSavedHost } from "@waypoint/web-core/store";
import type { ServerInfo } from "@waypoint/web-core/types";

export interface AuthState {
  // False until the browser has been read; the server render and hydration show nothing.
  ready: boolean;
  // The backend URL, port included, and the sign-in to it; no token shows the sign-in screen.
  host: string;
  token: string;
  // A line the sign-in screen shows: why the person is signed out.
  notice: string;
  // What the server on screen is called.
  hostName: string;
  servers: SavedServer[];
  // The saved server on screen, its sign-in run out or not.
  current: SavedServer | null;
}

const SERVER_STATE: AuthState = { ready: false, host: "", token: "", notice: "", hostName: "", servers: [], current: null };

// An address to sign in to, which leaves the server in use as it is until the sign-in succeeds.
type Asked = { url: string; name: string } | null;
let asked: Asked = null;
let cached: { from: ServersSnapshot; asked: Asked; state: AuthState } | null = null;
const listeners = new Set<() => void>();

onTokenRefused((token) => serverStore.refused(token));

function notice(snapshot: ServersSnapshot): string {
  if (snapshot.gone) return "Signed out.";
  return snapshot.current && !snapshot.token ? "Session expired. Log in again." : "";
}

function getSnapshot(): AuthState {
  const snapshot = serverStore.getSnapshot();
  if (cached?.from !== snapshot || cached.asked !== asked) {
    cached = {
      from: snapshot,
      asked,
      state: {
        ready: true,
        host: asked?.url ?? (snapshot.host || readSavedHost()),
        token: asked ? "" : snapshot.token,
        notice: asked ? "" : notice(snapshot),
        hostName: asked?.name ?? snapshot.current?.name ?? "",
        servers: snapshot.servers,
        current: snapshot.current,
      },
    };
  }
  return cached.state;
}

function emit() {
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const stop = serverStore.subscribe(listener);
  return () => {
    listeners.delete(listener);
    stop();
  };
}

export function signIn(host: string, token: string, info: ServerInfo | null = null, name = "") {
  asked = null;
  serverStore.signedIn({ url: host, token, info, name: name || describeHost(host) });
  emit();
}

export function switchServer(key: string) {
  asked = null;
  serverStore.switchTo(key);
  emit();
}

// Shows the saved server at `host` where this device is signed in to it, else asks for its sign-in.
export function switchHost(host: string, name = "") {
  const saved = serverStore.getSnapshot().servers.find((server) => server.token && sameOrigin(server.url, host));
  if (saved) {
    switchServer(saved.key);
    return;
  }
  asked = { url: host, name };
  emit();
}

export function signOutServer(key: string) {
  const ended = serverStore.signOut(key);
  if (ended?.token) void signOutToken(ended.url, ended.token);
  emit();
}

// The screens' hooks ask to be told of a refused sign-in. There is nothing to do here: the API
// client reports the token that was refused, and that server alone is signed out.
export function handleAuthFailure() {}

export function useAuth(): AuthState {
  return useSyncExternalStore(subscribe, getSnapshot, () => SERVER_STATE);
}
