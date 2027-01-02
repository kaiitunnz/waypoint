// Takes a saved server to another address, and renames it. An address is asked for its server's id
// before anything else goes to it, and the saved sign-in goes only to one that answers that id.

import { fetchServerId, isNoAnswer, login, renameServer, signOutToken, takesSignIn } from "./api";
import { sameOrigin } from "./backendAddress";
import { serverStore, type ServerStore } from "./servers";

// An address that never answers reads as unreachable after this long.
const EDIT_TIMEOUT_MS = 15_000;

export interface ServerChange {
  url: string;
  // "" keeps the name.
  name: string;
  // "" tries the saved sign-in.
  password: string;
}

export type ServerEdit =
  // `unnamed` is where the server, now at a new address, has yet to be given the name.
  | { kind: "saved"; unnamed?: { url: string; token: string } }
  // The address is taken with the server's password there.
  | { kind: "password" }
  // Another server answers there; `name` where it is a saved one.
  | { kind: "other-server"; name: string | null }
  | { kind: "unreachable" };

// Saves the change to the server `key`, or says what stands in its way, with nothing saved. A
// refused password or name is thrown, and so is `left`'s abort once the person has gone: a sign-in
// made by then is ended.
export async function editServer(
  key: string,
  { url, name, password }: ServerChange,
  left: AbortSignal,
  store: ServerStore = serverStore,
): Promise<ServerEdit> {
  const { servers, current } = store.getSnapshot();
  const server = servers.find((entry) => entry.key === key);
  const moves = server !== undefined && !sameOrigin(url, server.url);
  if (!server || (!moves && !name)) return { kind: "saved" };

  const signal = AbortSignal.timeout(EDIT_TIMEOUT_MS);
  let id: string | null;
  try {
    id = await fetchServerId(url, signal);
  } catch {
    return { kind: "unreachable" };
  }
  left.throwIfAborted();
  const other = servers.find((entry) => entry !== server && id !== null && entry.id === id);
  if (other || (id !== null && server.id !== null && id !== server.id)) {
    return { kind: "other-server", name: other?.name ?? null };
  }

  let { token } = server;
  if (moves) {
    try {
      if (password) token = await login(url, password, signal);
      // An address with no id to match is taken on the person's word, with its password.
      else if (id === null || id !== server.id || !(await takesSignIn(url, token, signal))) {
        return { kind: "password" };
      }
    } catch (error) {
      if (isNoAnswer(error)) return { kind: "unreachable" };
      throw error;
    }
    if (left.aborted && password) void signOutToken(url, token);
    left.throwIfAborted();
  }

  // A move of the server on screen mounts the app afresh, which then gives it the name.
  const held = moves && current?.key === key;
  if (name && id !== null && held) store.holdRename(token, name);
  if (moves) store.move(key, url, token);
  if (!name) return { kind: "saved" };
  // A server that says no id is too old to keep a name.
  if (id === null) store.rename(key, name);
  else if (!moves) store.identify(token, await renameServer(url, token, name));
  else if (!held) return { kind: "saved", unnamed: { url, token } };
  return { kind: "saved" };
}
