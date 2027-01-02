// Takes a saved server to another address, and renames it. An address is asked for its server's id
// before anything else goes to it, and the saved sign-in goes only to one that answers that id.

import { fetchServerId, isNoAnswer, login, renameServer, signOutToken, takesSignIn } from "./api";
import { sameOrigin } from "./backendAddress";
import { serverStore, type ServerStore } from "./servers";

// An address that never answers reads as unreachable after this long.
const EDIT_TIMEOUT_MS = 15_000;

export interface ServerChange {
  // "" keeps the address.
  url: string;
  // "" keeps the name.
  name: string;
  // "" tries the saved sign-in.
  password: string;
}

// What came of a change. Only `saved` has saved any of it.
export type ServerEdit =
  // `unnamed` is where the server, now at a new address, has yet to be given the name.
  | { kind: "saved"; unnamed?: { url: string; token: string } }
  // The address is taken with the server's password there.
  | { kind: "password" }
  // Another server answers there; `name` where it is a saved one.
  | { kind: "other-server"; name: string | null }
  // No answer; `moving` where the address was a new one.
  | { kind: "unreachable"; moving: boolean }
  // The password or the name did not go through.
  | { kind: "failed"; field: "password" | "name"; error: unknown }
  // The person left first, and a sign-in made by then is ended.
  | { kind: "left" };

export async function editServer(
  key: string,
  { url, name, password }: ServerChange,
  left: AbortSignal,
  store: ServerStore = serverStore,
): Promise<ServerEdit> {
  const { servers } = store.getSnapshot();
  const server = servers.find((entry) => entry.key === key);
  if (!server) return { kind: "saved" };
  const at = url || server.url;
  const moves = !sameOrigin(at, server.url);
  if (!moves && !name) return { kind: "saved" };

  const signal = AbortSignal.timeout(EDIT_TIMEOUT_MS);
  const unreachable: ServerEdit = { kind: "unreachable", moving: moves };
  let id: string | null;
  try {
    id = await fetchServerId(at, signal);
  } catch {
    return unreachable;
  }
  if (left.aborted) return { kind: "left" };
  const other = servers.find((entry) => entry !== server && id !== null && entry.id === id);
  if (other || (id !== null && server.id !== null && id !== server.id)) {
    return { kind: "other-server", name: other?.name ?? null };
  }

  let { token } = server;
  if (moves) {
    if (password) {
      try {
        token = await login(at, password, signal);
      } catch (error) {
        return isNoAnswer(error) ? unreachable : { kind: "failed", field: "password", error };
      }
    } else {
      // An address with no id to match is taken on the person's word, with its password.
      if (id === null || id !== server.id) return { kind: "password" };
      try {
        if (!(await takesSignIn(at, token, signal))) return { kind: "password" };
      } catch {
        return unreachable;
      }
    }
    if (left.aborted) {
      if (password) void signOutToken(at, token);
      return { kind: "left" };
    }
    // A move that mounts this tab afresh leaves the name to the new tree, since a notice raised in
    // the old one would go with it.
    const held = store.move(key, at, token, id === null ? "" : name);
    if (name && id !== null) return held ? { kind: "saved" } : { kind: "saved", unnamed: { url: at, token } };
  }

  if (!name) return { kind: "saved" };
  // A server that says no id is too old to keep a name.
  if (id === null) {
    store.renameLocally(key, name);
  } else {
    try {
      store.identify(token, await renameServer(at, token, name));
    } catch (error) {
      return isNoAnswer(error) ? unreachable : { kind: "failed", field: "name", error };
    }
  }
  return { kind: "saved" };
}
