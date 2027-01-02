"use client";

import {
  AssistantAttachRequest,
  AssistantResetRequest,
  AssistantSummary,
  AttachmentSpec,
  Backend,
  BackendDescriptor,
  BackendModelListResponse,
  BoardChannel,
  BoardEntry,
  EventRecord,
  EventsPage,
  InboxApprovalAnswer,
  InboxAttachmentRef,
  InboxItem,
  InboxQuestionAnswer,
  InboxStatus,
  LaunchSettingsUpdate,
  LinkGrants,
  LinksResponse,
  LinkView,
  ServerRef,
  ManagerStateResponse,
  ManagerSummary,
  ManagerTicketListQuery,
  ManagerTicketPage,
  PendingAsksSnapshot,
  PendingQuestionsSnapshot,
  MeResponse,
  ServerInfo,
  MessageSchedule,
  ScheduleCreateRequest,
  SessionCreateRequest,
  ScheduledSession,
  SessionLaunchSettings,
  SessionCompletionsResponse,
  SessionCommandInvocation,
  SessionAttachment,
  SessionEnvelope,
  SessionPreset,
  SessionPresetSummary,
  SessionPresetWriteRequest,
  SessionRecord,
  TelemetryActivity,
  TelemetryDeleteResponse,
  TelemetryDrilldown,
  TelemetryFactKind,
  TelemetryHealth,
  TelemetryInstance,
  TelemetryOverview,
  TelemetrySettingsResponse,
  TelemetryTokens,
  TokenGroupBy,
  Insight,
  NLGenerateAck,
  NLInsightResponse,
  UsageDashboardResponse,
  UsageLimitSource,
  UsageProviderOption,
  ForkPoints,
  ForkOptions,
} from "./types";
import { parseDiffPreviewPayload, type EventDiffPreview } from "./events";
import { syncServerClock } from "./serverClock";
import { parseTerminalFrame } from "./session/terminal";
import type { TelemetryFiltersState, TelemetryRangeState } from "./telemetry";
import { telemetryParams } from "./telemetry";

export class AuthError extends Error {
  constructor(message = "session expired") {
    super(message);
    this.name = "AuthError";
  }
}

// What the server says can be done about a refusal.
export type RefusalCode =
  | "ssh-master-required"
  | "request-closed"
  | "request-in-terminal"
  | "waiting-on-dialog"
  | LinkRefusalCode;

// The refusals of a linking, whose detail is the sentence for a person.
export type LinkRefusalCode =
  | "link-busy"
  | "link-ended"
  | "link-name-taken"
  | "link-no-way"
  | "link-refused"
  | "link-self"
  | "link-unfinished"
  | "link-unknown-server"
  | "link-unreachable"
  | "link-unsupported"
  | "link-untrusted"
  | "link-wrong-server";

// What a refusal names beside its detail.
export interface RefusalNames {
  code?: RefusalCode | null;
  // The password-auth SSH target to connect first.
  launchTargetId?: string | null;
}

// A non-2xx answer other than 401, with the HTTP status for callers that react to one.
export class ApiError extends Error {
  readonly status: number;
  // The one session in the way of the request, where the server names it.
  readonly sessionId: string | null;
  readonly code: RefusalCode | null;
  readonly launchTargetId: string | null;

  constructor(message: string, status: number, sessionId: string | null = null, names: RefusalNames = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.sessionId = sessionId;
    this.code = names.code ?? null;
    this.launchTargetId = names.launchTargetId ?? null;
  }
}

// Who is told of a sign-in a server refused, with its token and the address it was refused at.
const tokenRefusedListeners = new Set<(token: string, url: string) => void>();

export function onTokenRefused(listener: (token: string, url: string) => void): () => void {
  tokenRefusedListeners.add(listener);
  return () => tokenRefusedListeners.delete(listener);
}

function tokenRefused(token: string, url: string): void {
  for (const listener of tokenRefusedListeners) listener(token, url);
}

// The API calls go through here, so a refused sign-in is reported with the token and the address it
// used, whichever screen asked and whichever server is on screen by then.
export async function request(input: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(input, init);
  if (response.status === 401) {
    const bearer = new Headers(init?.headers).get("Authorization");
    if (bearer?.startsWith("Bearer ")) tokenRefused(bearer.slice("Bearer ".length), input);
  }
  return response;
}

export async function probeBackend(host: string, signal?: AbortSignal): Promise<boolean> {
  try {
    const response = await request(`${host}/health`, { cache: "no-store", signal });
    return response.ok;
  } catch {
    return false;
  }
}

export interface ServerHealth {
  // Null from a server too old to say one.
  id: string | null;
  // Whether it can be linked with another.
  links: boolean;
}

// What the server at `host` says without a sign-in. Throws where no server answers.
export async function fetchServerHealth(host: string, signal?: AbortSignal): Promise<ServerHealth> {
  const response = await fetch(`${host}/health`, { cache: "no-store", signal });
  await ensureOk(response, "failed to reach the server");
  const { server_id: id, links } = (await response.json()) as { server_id?: unknown; links?: unknown };
  return { id: typeof id === "string" && id ? id : null, links: links === true };
}

// The id of the server at `host`; null from one too old to say it. Throws where no server answers.
export async function fetchServerId(host: string, signal?: AbortSignal): Promise<string | null> {
  return (await fetchServerHealth(host, signal)).id;
}

// Whether `host` takes the sign-in `token`. Past `request`: an address tried for a saved server is
// not yet its own, so a refusal there says nothing of the sign-in the device keeps.
export async function takesSignIn(host: string, token: string, signal?: AbortSignal): Promise<boolean> {
  const response = await fetch(`${host}/api/server`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal,
  });
  if (response.status === 401) return false;
  await ensureOk(response, "failed to read the server");
  return true;
}

// Whether a request failed for want of an answer: fetch throws a TypeError, a DOMException once the
// time is up, and reading a page where a server's answer should be, as at the app's own port, a
// SyntaxError.
export function isNoAnswer(error: unknown): boolean {
  return error instanceof TypeError || error instanceof DOMException || error instanceof SyntaxError;
}

export async function login(host: string, password: string, signal?: AbortSignal): Promise<string> {
  const response = await request(`${host}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
    signal,
  });
  const payload = await response.json();
  if (!response.ok || !payload.token) {
    throw new Error(payload.detail ?? "login failed");
  }
  return payload.token as string;
}

// Ends the sign-in on the server. Nothing waits on it: the device is signed out either way, and
// a server that does not know the route keeps the token until it expires.
export async function signOutToken(host: string, token: string): Promise<void> {
  try {
    await request(`${host}/api/auth/logout`, { method: "POST", headers: { Authorization: `Bearer ${token}` } });
  } catch {
    return;
  }
}

// The server's id, name and version; null from a server too old to say.
export async function fetchServerInfo(host: string, token: string, signal?: AbortSignal): Promise<ServerInfo | null> {
  const response = await request(`${host}/api/server`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal,
  });
  if (response.status === 404) return null;
  await ensureOk(response, "failed to read the server");
  return (await response.json()) as ServerInfo;
}

export async function renameServer(host: string, token: string, name: string): Promise<ServerInfo> {
  const response = await request(`${host}/api/server`, {
    method: "PATCH",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  await ensureOk(response, "failed to rename the server");
  return (await response.json()) as ServerInfo;
}

function linkRequest(token: string, method: string, body?: unknown): RequestInit {
  const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  return { method, headers, cache: "no-store", body: body === undefined ? undefined : JSON.stringify(body) };
}

// The server's links; null from a server that knows none.
export async function fetchLinks(host: string, token: string, signal?: AbortSignal): Promise<LinksResponse | null> {
  const response = await request(`${host}/api/links`, { ...linkRequest(token, "GET"), signal });
  if (response.status === 404) return null;
  await ensureOk(response, "failed to read the linked servers");
  return (await response.json()) as LinksResponse;
}

// Settles what is unfinished and asks each linked server what it allows.
export async function checkLinks(host: string, token: string): Promise<LinksResponse> {
  const response = await request(`${host}/api/links/check`, linkRequest(token, "POST"));
  await ensureOk(response, "failed to check the linked servers");
  return (await response.json()) as LinksResponse;
}

// Refused unless the server at `host` reaches `server` at `address`.
export async function probeLink(host: string, token: string, server: ServerRef, address: string): Promise<void> {
  const response = await request(`${host}/api/links/probe`, linkRequest(token, "POST", { server, address }));
  await ensureOk(response, "failed to reach the server");
}

// A key for `server` to link with, which allows what `grants` says.
export async function inviteLink(host: string, token: string, server: ServerRef, grants: LinkGrants): Promise<string> {
  const response = await request(`${host}/api/links/invites`, linkRequest(token, "POST", { server, ...grants }));
  await ensureOk(response, "failed to link the servers");
  return ((await response.json()) as { key: string }).key;
}

// The grants are those of the way back.
export interface LinkRequestBody extends LinkGrants {
  server: ServerRef;
  address: string;
  key: string;
  // Where `server` is to call this one; null for one way.
  back: string | null;
}

export async function createLink(host: string, token: string, body: LinkRequestBody): Promise<LinkView> {
  const response = await request(`${host}/api/links`, linkRequest(token, "POST", body));
  await ensureOk(response, "failed to link the servers");
  return (await response.json()) as LinkView;
}

export async function updateLink(
  host: string,
  token: string,
  serverId: string,
  change: Partial<LinkGrants> & { address?: string },
): Promise<LinkView> {
  const response = await request(`${host}/api/links/${serverId}`, linkRequest(token, "PATCH", change));
  await ensureOk(response, "failed to change the link");
  return (await response.json()) as LinkView;
}

export async function removeLink(host: string, token: string, serverId: string, way: "out" | "in" | "both"): Promise<void> {
  const response = await request(`${host}/api/links/${serverId}?way=${way}`, linkRequest(token, "DELETE"));
  await ensureOk(response, "failed to remove the link");
}

export interface LiveSessionList {
  sessions: SessionRecord[];
  historyCount: number;
  historyRevision: string;
}

export function parseLiveSessionList(payload: Record<string, unknown>): LiveSessionList {
  return {
    sessions: payload.sessions as SessionRecord[],
    historyCount: typeof payload.history_count === "number" ? payload.history_count : 0,
    historyRevision:
      typeof payload.history_revision === "string" ? payload.history_revision : "",
  };
}

export async function fetchLiveSessions(host: string, token: string): Promise<LiveSessionList> {
  const response = await request(`${host}/api/sessions?scope=live`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch sessions");
  return parseLiveSessionList(await response.json());
}

export async function fetchSessionsByIds(
  host: string,
  token: string,
  sessionIds: string[],
): Promise<SessionRecord[]> {
  const params = new URLSearchParams();
  for (const sessionId of sessionIds) params.append("id", sessionId);
  const response = await request(`${host}/api/sessions?${params.toString()}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch sessions");
  const payload = await response.json();
  return payload.sessions as SessionRecord[];
}

export interface SessionHistoryPage {
  sessions: SessionRecord[];
  has_more: boolean;
  cursor: string | null;
  total: number;
}

export async function fetchSessionHistory(
  host: string,
  token: string,
  options: {
    query?: string;
    cursor?: string | null;
    limit?: number;
    excludeSources?: readonly string[];
    signal?: AbortSignal;
  } = {},
): Promise<SessionHistoryPage> {
  const params = new URLSearchParams();
  if (options.query) params.set("q", options.query);
  if (options.cursor) params.set("cursor", options.cursor);
  if (options.limit !== undefined) params.set("limit", String(options.limit));
  for (const source of options.excludeSources ?? []) params.append("exclude_source", source);
  const response = await request(`${host}/api/sessions/history?${params.toString()}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: options.signal,
  });
  await ensureOk(response, "failed to load session history");
  return (await response.json()) as SessionHistoryPage;
}

export async function deleteExitedSessions(host: string, token: string): Promise<number> {
  const response = await request(`${host}/api/sessions/delete-exited`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to delete exited sessions");
  const payload = await response.json();
  return typeof payload.queued === "number" ? payload.queued : 0;
}

export async function fetchBackendThreads<T = unknown>(
  host: string,
  token: string,
  backend: string,
  options: { launchTargetId?: string | null; accountProfileId?: string | null } = {},
): Promise<T[]> {
  const params = new URLSearchParams();
  if (options.launchTargetId) {
    params.set("launch_target_id", options.launchTargetId);
  }
  if (options.accountProfileId) {
    params.set("account_profile_id", options.accountProfileId);
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  const response = await request(
    `${host}/api/backends/${backend}/threads${suffix}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, `failed to fetch ${backend} threads`);
  const payload = await response.json();
  return (payload.threads ?? []) as T[];
}

export async function fetchMe(host: string, token: string): Promise<MeResponse> {
  const response = await request(`${host}/api/me`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch backend settings");
  return (await response.json()) as MeResponse;
}

export async function resetAssistant(
  host: string,
  token: string,
  body: AssistantResetRequest = {},
): Promise<AssistantSummary> {
  const response = await request(`${host}/api/assistant/reset`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  await ensureOk(response, "failed to reset assistant");
  return (await response.json()) as AssistantSummary;
}

export async function attachAssistant(
  host: string,
  token: string,
  body: AssistantAttachRequest,
): Promise<AssistantSummary> {
  const response = await request(`${host}/api/assistant/attach`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  await ensureOk(response, "failed to attach thread");
  return (await response.json()) as AssistantSummary;
}

export async function terminateAssistant(
  host: string,
  token: string,
): Promise<AssistantSummary> {
  const response = await request(`${host}/api/assistant/terminate`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to terminate assistant");
  return (await response.json()) as AssistantSummary;
}

export async function reattachAssistant(
  host: string,
  token: string,
): Promise<AssistantSummary> {
  const response = await request(`${host}/api/assistant/reattach`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to reattach assistant");
  return (await response.json()) as AssistantSummary;
}

export async function fetchBackends(
  host: string,
  token: string,
): Promise<BackendDescriptor[]> {
  const response = await request(`${host}/api/backends`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch backend catalog");
  const payload = await response.json();
  return (payload.backends ?? []) as BackendDescriptor[];
}

export async function fetchSession(host: string, token: string, sessionId: string): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch session");
  const payload = await response.json();
  return payload.session as SessionRecord;
}

export async function fetchSessionCompletionsResponse(
  host: string,
  token: string,
  sessionId: string,
  trigger: string,
  forceRefresh = false,
  signal?: AbortSignal,
): Promise<SessionCompletionsResponse> {
  const params = new URLSearchParams();
  params.set("trigger", trigger);
  if (forceRefresh) {
    params.set("force_refresh", "true");
  }
  const response = await request(
    `${host}/api/sessions/${sessionId}/completions?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal,
    },
  );
  await ensureOk(response, "failed to fetch command completions");
  const payload = (await response.json()) as Partial<SessionCompletionsResponse>;
  return {
    completions: payload.completions ?? [],
    refreshing: payload.refreshing ?? false,
  };
}

export async function fetchEvents(
  host: string,
  token: string,
  sessionId: string,
  options: { messages?: number; beforeSequence?: number; afterId?: number; signal?: AbortSignal } = {},
): Promise<EventsPage> {
  const params = new URLSearchParams();
  // Every event newer than this id, unbounded: how a client catches up after a gap.
  if (options.afterId !== undefined) {
    params.set("cursor", String(options.afterId));
  }
  if (options.messages !== undefined) {
    params.set("messages", String(options.messages));
  }
  if (options.beforeSequence !== undefined) {
    params.set("before_sequence", String(options.beforeSequence));
  }
  const query = params.toString();
  const url = `${host}/api/sessions/${sessionId}/events${query ? `?${query}` : ""}`;
  const response = await request(url, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: options.signal,
  });
  await ensureOk(response, "failed to fetch events");
  const payload = await response.json();
  return {
    events: (payload.events ?? []) as EventRecord[],
    has_more: Boolean(payload.has_more),
    latest_todo: (payload.latest_todo as EventRecord | null) ?? null,
    pending_questions:
      (payload.pending_questions as PendingQuestionsSnapshot | null) ?? null,
  };
}

export async function createSession(
  host: string,
  token: string,
  payload: SessionCreateRequest,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  await ensureOk(response, "failed to create session");
  const body = await response.json();
  return body.session as SessionRecord;
}

// Detail token the backend returns (HTTP 409) when a launch targets a
// password-auth SSH host whose ControlMaster is not connected yet.
export const SSH_MASTER_REQUIRED_DETAIL = "ssh-master-required";

// Detail token the backend returns (HTTP 400) when a launch's working
// directory does not exist; the client surfaces it inline on the cwd field.
export const CWD_NOT_FOUND_DETAIL = "cwd-not-found";

export interface LaunchTargetConnectResult {
  target_id: string;
  connected: boolean;
  detail?: string | null;
}

export async function connectLaunchTarget(
  host: string,
  token: string,
  targetId: string,
  password: string,
): Promise<LaunchTargetConnectResult> {
  const response = await request(
    `${host}/api/launch-targets/${encodeURIComponent(targetId)}/connect`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ password }),
    },
  );
  await ensureOk(response, "failed to connect launch target");
  return (await response.json()) as LaunchTargetConnectResult;
}

export async function fetchLaunchTargetStatus(
  host: string,
  token: string,
  targetId: string,
): Promise<LaunchTargetConnectResult> {
  const response = await request(
    `${host}/api/launch-targets/${encodeURIComponent(targetId)}/status`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to fetch launch target status");
  return (await response.json()) as LaunchTargetConnectResult;
}

export async function disconnectLaunchTarget(
  host: string,
  token: string,
  targetId: string,
): Promise<void> {
  const response = await request(
    `${host}/api/launch-targets/${encodeURIComponent(targetId)}/disconnect`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to disconnect launch target");
}

const NO_FORK_OPTIONS: ForkOptions = { messages: null, compaction: null, summary: null };

export async function getForkOptions(host: string, token: string, sessionId: string): Promise<ForkOptions> {
  const response = await request(`${host}/api/sessions/${sessionId}/fork-options`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  // A server without the route forks only the whole conversation, and takes any point for that.
  if (response.status === 404 && (await readErrorBody(response.clone())).detail === "Not Found") return { ...NO_FORK_OPTIONS, whole_only: true };
  await ensureOk(response, "failed to read where a fork can start and end");
  return (await response.json()) as ForkOptions;
}

export async function forkSession(
  host: string,
  token: string,
  sessionId: string,
  points?: ForkPoints,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/fork`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: points ? JSON.stringify(points) : undefined,
  });
  await ensureOk(response, "failed to fork session");
  const body = await response.json();
  return body.session as SessionRecord;
}

// Clone a source session's launch settings into a fresh managed session.
// Body-less: the source's launch_env (which may hold secrets) is copied
// server-side and never serialized to the browser.
export async function cloneSession(
  host: string,
  token: string,
  sessionId: string,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/clone`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
  });
  await ensureOk(response, "failed to clone session");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function attachTmux(
  host: string,
  token: string,
  payload: Record<string, unknown>,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/attach-tmux`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  await ensureOk(response, "failed to attach session");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function importBackendThread(
  host: string,
  token: string,
  backend: string,
  payload: Record<string, unknown>,
): Promise<SessionRecord> {
  const response = await request(
    `${host}/api/backends/${backend}/sessions/import`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    },
  );
  await ensureOk(response, `failed to import ${backend} thread`);
  const body = await response.json();
  return body.session as SessionRecord;
}

// What a failed thread delete says where the server gives no reason.
export const THREAD_NOT_DELETED = "The server couldn't delete it. Try again.";

export async function deleteThread(
  host: string,
  token: string,
  backend: string,
  threadId: string,
  launchTargetId?: string | null,
  accountProfileId?: string | null,
): Promise<void> {
  const params = new URLSearchParams();
  if (launchTargetId) {
    params.set("launch_target_id", launchTargetId);
  }
  if (accountProfileId) {
    params.set("account_profile_id", accountProfileId);
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  const response = await request(
    `${host}/api/backends/${backend}/threads/${encodeURIComponent(threadId)}${suffix}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, THREAD_NOT_DELETED);
}

// Child directories completing a typed absolute or `~`-relative path on the
// local host (no target) or an SSH launch target.
export async function fetchDirectorySuggestions(
  host: string,
  token: string,
  prefix: string,
  launchTargetId: string | null,
  signal?: AbortSignal,
): Promise<string[]> {
  const params = new URLSearchParams({ prefix });
  if (launchTargetId) {
    params.set("launch_target_id", launchTargetId);
  }
  const response = await request(`${host}/api/directories?${params.toString()}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal,
  });
  await ensureOk(response, "failed to fetch directory suggestions");
  const payload = await response.json();
  return Array.isArray(payload.directories) ? payload.directories : [];
}

export async function postAction(
  host: string,
  token: string,
  sessionId: string,
  action: "interrupt" | "resume" | "terminate" | "reattach",
): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}/${action}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, `failed to ${action}`);
}

export async function refreshSessionRateLimitUsage(
  host: string,
  token: string,
  sessionId: string,
): Promise<SessionRecord> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/rate-limit-usage/refresh`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to refresh rate-limit usage");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function setContextWatchPhase(
  host: string,
  token: string,
  sessionId: string,
  phase: "user-held" | "normal",
): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}/context-watch/phase`, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ phase }),
  });
  await ensureOk(response, phase === "user-held" ? "failed to hold the context watch" : "failed to release the context watch");
}

export async function stopContextWatch(host: string, token: string, sessionId: string): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}/context-watch`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to stop the context watch");
}

export async function fetchUsageDashboard(
  host: string,
  token: string,
): Promise<UsageDashboardResponse> {
  const response = await request(`${host}/api/usage`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch usage dashboard");
  return (await response.json()) as UsageDashboardResponse;
}

export async function refreshUsageDashboard(
  host: string,
  token: string,
): Promise<UsageDashboardResponse> {
  const response = await request(`${host}/api/usage/refresh`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to refresh usage dashboard");
  return (await response.json()) as UsageDashboardResponse;
}

export async function fetchUsageProviderOptions(
  host: string,
  token: string,
): Promise<UsageProviderOption[]> {
  const response = await request(`${host}/api/usage-provider-options`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch usage-provider options");
  const body = await response.json();
  return (body.usage_provider_options ?? []) as UsageProviderOption[];
}

export async function setUsageLimitSource(
  host: string,
  token: string,
  sessionId: string,
  selection: {
    usage_limit_source: UsageLimitSource;
    usage_provider_id?: string | null;
    usage_provider_account_key?: string | null;
  },
): Promise<SessionRecord> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/usage-limit-source`,
    {
      method: "PATCH",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(selection),
    },
  );
  await ensureOk(response, "failed to update usage limit source");
  const body = await response.json();
  return body.session as SessionRecord;
}

// ── Telemetry (CONTRACT.md §4 — /api/telemetry/*) ────────────────────────

export async function fetchTelemetryOverview(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
): Promise<TelemetryOverview> {
  const response = await request(
    `${host}/api/telemetry/overview?${telemetryParams(range, filters).toString()}`,
    { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" },
  );
  await ensureOk(response, "failed to fetch telemetry overview");
  return (await response.json()) as TelemetryOverview;
}

export async function fetchTelemetryTokens(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
  groupBy: TokenGroupBy,
): Promise<TelemetryTokens> {
  const params = telemetryParams(range, filters, { group_by: groupBy });
  const response = await request(`${host}/api/telemetry/tokens?${params.toString()}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch telemetry tokens");
  return (await response.json()) as TelemetryTokens;
}

export async function fetchTelemetryActivity(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
): Promise<TelemetryActivity> {
  const response = await request(
    `${host}/api/telemetry/activity?${telemetryParams(range, filters).toString()}`,
    { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" },
  );
  await ensureOk(response, "failed to fetch telemetry activity");
  return (await response.json()) as TelemetryActivity;
}

export async function fetchTelemetryHealth(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
): Promise<TelemetryHealth> {
  const response = await request(
    `${host}/api/telemetry/health?${telemetryParams(range, filters).toString()}`,
    { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" },
  );
  await ensureOk(response, "failed to fetch telemetry health");
  return (await response.json()) as TelemetryHealth;
}

export async function fetchTelemetryDrilldown(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
  kind: TelemetryFactKind,
  page: number,
  pageSize: number,
): Promise<TelemetryDrilldown> {
  const params = telemetryParams(range, filters, {
    kind,
    page,
    page_size: pageSize,
  });
  const response = await request(`${host}/api/telemetry/drilldown?${params.toString()}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch telemetry drilldown");
  return (await response.json()) as TelemetryDrilldown;
}

export async function fetchTelemetryInsights(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
): Promise<Insight[]> {
  const response = await request(
    `${host}/api/telemetry/insights?${telemetryParams(range, filters).toString()}`,
    { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" },
  );
  await ensureOk(response, "failed to fetch telemetry insights");
  const payload = await response.json();
  return (payload.insights ?? []) as Insight[];
}

export async function dismissTelemetryInsight(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
  signature: string,
): Promise<void> {
  const params = telemetryParams(range, filters);
  const response = await request(
    `${host}/api/telemetry/insights/${encodeURIComponent(signature)}/dismiss?${params.toString()}`,
    { method: "POST", headers: { Authorization: `Bearer ${token}` } },
  );
  await ensureOk(response, "failed to dismiss insight");
}

export async function fetchTelemetrySettings(
  host: string,
  token: string,
): Promise<TelemetrySettingsResponse> {
  const response = await request(`${host}/api/telemetry/settings`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch telemetry settings");
  return (await response.json()) as TelemetrySettingsResponse;
}

export async function deleteTelemetry(
  host: string,
  token: string,
): Promise<TelemetryDeleteResponse> {
  const response = await request(`${host}/api/telemetry`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to delete telemetry");
  return (await response.json()) as TelemetryDeleteResponse;
}

// ── Instance health & capacity ───────────────────────────────────────────

export async function fetchTelemetryInstance(
  host: string,
  token: string,
): Promise<TelemetryInstance> {
  const response = await request(`${host}/api/telemetry/instance`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch instance health");
  return (await response.json()) as TelemetryInstance;
}

export async function refreshTelemetryInstance(
  host: string,
  token: string,
): Promise<TelemetryInstance> {
  const response = await request(`${host}/api/telemetry/instance/refresh`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to refresh instance health");
  return (await response.json()) as TelemetryInstance;
}

// ── NL insight (PR-NL — CONTRACT-NL.md §4) ───────────────────────────────
//
// Gated on `telemetry_nl.enabled`: the backend answers 404/409 while the
// feature is off. That is the expected "not opted in" state, not a fetch
// failure — both functions resolve to `null` rather than throwing so the
// UI shows an opt-in prompt instead of an error banner.

export async function fetchNLInsight(
  host: string,
  token: string,
): Promise<NLInsightResponse | null> {
  const response = await request(`${host}/api/telemetry/nl-insight`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  if (response.status === 404 || response.status === 409) {
    return null;
  }
  await ensureOk(response, "failed to fetch NL insight");
  return (await response.json()) as NLInsightResponse;
}

// Triggers a regeneration and returns immediately (HTTP 202) — the run is
// detached server-side, and its outcome arrives via the WebSocket nl_insight_
// status frame / the `generation` field on the GET, not this response. Resolves
// to `null` while the feature is off (404).
export async function generateNLInsight(
  host: string,
  token: string,
  range: TelemetryRangeState,
  filters: TelemetryFiltersState,
): Promise<NLGenerateAck | null> {
  const params = telemetryParams(range, filters);
  const response = await request(`${host}/api/telemetry/nl-insight?${params.toString()}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  if (response.status === 404) {
    return null;
  }
  await ensureOk(response, "failed to generate NL insight");
  return (await response.json()) as NLGenerateAck;
}

// Register/renew a visible-tab presence lease for a session.
export async function registerSessionPresence(
  host: string,
  token: string,
  sessionId: string,
  viewerId: string,
): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}/presence`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ viewer_id: viewerId }),
  });
  await ensureOk(response, "failed to register session presence");
}

// Release a presence lease. `keepalive` lets the request outlive an unmounting
// page; the lease TTL is the fallback when it can't be sent.
export async function releaseSessionPresence(
  host: string,
  token: string,
  sessionId: string,
  viewerId: string,
  options: { keepalive?: boolean } = {},
): Promise<void> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/presence/${encodeURIComponent(viewerId)}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
      keepalive: options.keepalive,
    },
  );
  await ensureOk(response, "failed to release session presence");
}

export async function setSessionPermissionMode(
  host: string,
  token: string,
  sessionId: string,
  mode: string,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/mode`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ mode }),
  });
  await ensureOk(response, "failed to update permission mode");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function fetchLaunchSettings(
  host: string,
  token: string,
  sessionId: string,
): Promise<SessionLaunchSettings> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/launch-settings`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  await ensureOk(response, "failed to load launch settings");
  return (await response.json()) as SessionLaunchSettings;
}

export async function updateLaunchSettings(
  host: string,
  token: string,
  sessionId: string,
  update: LaunchSettingsUpdate,
): Promise<SessionRecord> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/launch-settings`,
    {
      method: "PATCH",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(update),
    },
  );
  await ensureOk(response, "failed to update launch settings");
  const body = await response.json();
  return body.session as SessionRecord;
}

// Detail token the backend returns (HTTP 409) when a change sent with `allowRestart: false` would
// restart the session.
export const RESTART_REQUIRED_DETAIL = "restart-required";

export function isRestartRequired(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.message === RESTART_REQUIRED_DETAIL;
}

export async function setSessionModel(
  host: string,
  token: string,
  sessionId: string,
  model: string | null,
  // False has the backend refuse a change that would restart the session.
  { allowRestart = true }: { allowRestart?: boolean } = {},
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/model`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(allowRestart ? { model } : { model, allow_restart: false }),
  });
  await ensureOk(response, "failed to update model");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function setSessionEffort(
  host: string,
  token: string,
  sessionId: string,
  effort: string | null,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/effort`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ effort }),
  });
  await ensureOk(response, "failed to update effort");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function fetchBackendModels(
  host: string,
  token: string,
  backend: Backend,
  options: {
    launchTargetId?: string | null;
    includeHidden?: boolean;
    accountProfileId?: string | null;
  } = {},
): Promise<BackendModelListResponse> {
  const params = new URLSearchParams();
  if (options.launchTargetId) {
    params.set("launch_target_id", options.launchTargetId);
  }
  if (options.includeHidden) {
    params.set("include_hidden", "true");
  }
  if (options.accountProfileId) {
    params.set("account_profile_id", options.accountProfileId);
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  const response = await request(`${host}/api/backends/${backend}/models${suffix}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch backend models");
  return (await response.json()) as BackendModelListResponse;
}

export async function setSessionTitle(
  host: string,
  token: string,
  sessionId: string,
  title: string,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/title`, {
    method: "PATCH",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ title }),
  });
  await ensureOk(response, "failed to update session title");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function setSessionPinned(
  host: string,
  token: string,
  sessionId: string,
  pinned: boolean,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/pin`, {
    method: pinned ? "POST" : "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, pinned ? "failed to pin session" : "failed to unpin session");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function setSessionFocus(
  host: string,
  token: string,
  sessionId: string,
  enabled: boolean,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/focus`, {
    method: enabled ? "POST" : "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, enabled ? "failed to turn on Focus" : "failed to turn off Focus");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function setTaskDockDismissed(
  host: string,
  token: string,
  sessionId: string,
  sequence: number | null,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/task-dock/dismiss`, {
    method: sequence === null ? "DELETE" : "POST",
    headers:
      sequence === null
        ? { Authorization: `Bearer ${token}` }
        : { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: sequence === null ? undefined : JSON.stringify({ sequence }),
  });
  await ensureOk(
    response,
    sequence === null ? "failed to show task progress" : "failed to dismiss task progress",
  );
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function releaseHeldMessages(
  host: string,
  token: string,
  target: { heldId: string } | { sessionId: string },
): Promise<void> {
  const path =
    "heldId" in target
      ? `/api/held-messages/${encodeURIComponent(target.heldId)}/release`
      : `/api/sessions/${target.sessionId}/held-messages/release`;
  const response = await request(`${host}${path}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to release held messages");
}

export async function cancelHeldMessages(
  host: string,
  token: string,
  target: { heldId: string } | { sessionId: string },
): Promise<void> {
  const path =
    "heldId" in target
      ? `/api/held-messages/${encodeURIComponent(target.heldId)}`
      : `/api/sessions/${target.sessionId}/held-messages`;
  const response = await request(`${host}${path}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to cancel held messages");
}

export async function fetchSchedules(host: string, token: string): Promise<ScheduledSession[]> {
  const response = await request(`${host}/api/schedules`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch schedules");
  const payload = await response.json();
  return payload.schedules as ScheduledSession[];
}

export async function createSchedule(
  host: string,
  token: string,
  payload: ScheduleCreateRequest,
): Promise<ScheduledSession> {
  const response = await request(`${host}/api/schedules`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  await ensureOk(response, "failed to create schedule");
  const body = await response.json();
  return body.schedule as ScheduledSession;
}

export async function previewSchedule(
  host: string,
  token: string,
  cron: string,
  timezone: string,
  startAt?: string | null,
  count = 3,
): Promise<string[]> {
  const response = await request(`${host}/api/schedules/preview`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ cron, timezone, start_at: startAt ?? null, count }),
  });
  await ensureOk(response, "failed to preview schedule");
  const payload = await response.json();
  return payload.occurrences as string[];
}

export async function cancelSchedule(host: string, token: string, scheduleId: string): Promise<void> {
  const response = await request(`${host}/api/schedules/${scheduleId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to cancel schedule");
}

export async function clearScheduleHistory(host: string, token: string): Promise<number> {
  const response = await request(`${host}/api/schedules/clear-history`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to clear schedule history");
  const payload = (await response.json()) as { removed?: number };
  return payload.removed ?? 0;
}

// ── Session presets ──────────────────────────────────────────────────────

// Fetch one preset. Pass includeSecretValues to get launch_env values back
// (required before hydrating a form from a preset that has env vars); the
// list/bootstrap payloads are always redacted.
export async function fetchSessionPreset(
  host: string,
  token: string,
  presetId: string,
  includeSecretValues = false,
): Promise<SessionPreset> {
  const query = includeSecretValues ? "?include_secret_values=true" : "";
  const response = await request(
    `${host}/api/session-presets/${presetId}${query}`,
    { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" },
  );
  await ensureOk(response, "failed to fetch preset");
  const body = await response.json();
  return body.preset as SessionPreset;
}

export async function createSessionPreset(
  host: string,
  token: string,
  payload: SessionPresetWriteRequest,
): Promise<SessionPresetSummary> {
  const response = await request(`${host}/api/session-presets`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  await ensureOk(response, "failed to create preset");
  const body = await response.json();
  return body.preset as SessionPresetSummary;
}

export async function updateSessionPreset(
  host: string,
  token: string,
  presetId: string,
  payload: SessionPresetWriteRequest,
): Promise<SessionPresetSummary> {
  const response = await request(`${host}/api/session-presets/${presetId}`, {
    method: "PATCH",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  await ensureOk(response, "failed to update preset");
  const body = await response.json();
  return body.preset as SessionPresetSummary;
}

export async function deleteSessionPreset(
  host: string,
  token: string,
  presetId: string,
): Promise<void> {
  const response = await request(`${host}/api/session-presets/${presetId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to delete preset");
}

export async function setDefaultSessionPreset(
  host: string,
  token: string,
  presetId: string,
): Promise<SessionPresetSummary> {
  const response = await request(
    `${host}/api/session-presets/${presetId}/default`,
    { method: "POST", headers: { Authorization: `Bearer ${token}` } },
  );
  await ensureOk(response, "failed to set default preset");
  const body = await response.json();
  return body.preset as SessionPresetSummary;
}

export async function clearDefaultSessionPreset(
  host: string,
  token: string,
): Promise<void> {
  const response = await request(`${host}/api/session-presets/default`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to clear default preset");
}

export async function fetchMessageSchedules(
  host: string,
  token: string,
  sessionId?: string,
): Promise<MessageSchedule[]> {
  const params = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const response = await request(`${host}/api/message-schedules${params}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch message schedules");
  const payload = await response.json();
  return (payload.message_schedules ?? []) as MessageSchedule[];
}

export async function createMessageSchedule(
  host: string,
  token: string,
  sessionId: string,
  text: string,
  options: {
    submit?: boolean;
    delaySeconds?: number | null;
    scheduledAt?: string | null;
    cron?: string | null;
    timezone?: string | null;
    startAt?: string | null;
    trigger?: "time" | "idle" | null;
    idleBatchMode?: "with_previous" | "next_cycle" | null;
    command?: SessionCommandInvocation | null;
    attachments?: string[] | null;
  } = {},
): Promise<MessageSchedule> {
  const body: Record<string, unknown> = { text, submit: options.submit ?? true };
  if (options.delaySeconds != null) body.delay_seconds = options.delaySeconds;
  if (options.scheduledAt != null) body.scheduled_at = options.scheduledAt;
  if (options.cron != null) body.cron = options.cron;
  if (options.timezone != null) body.timezone = options.timezone;
  if (options.startAt != null) body.start_at = options.startAt;
  if (options.trigger != null) body.trigger = options.trigger;
  if (options.idleBatchMode != null) body.idle_batch_mode = options.idleBatchMode;
  if (options.command != null) body.command = options.command;
  if (options.attachments != null && options.attachments.length)
    body.attachments = options.attachments;
  const response = await request(
    `${host}/api/sessions/${sessionId}/message-schedules`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
    },
  );
  await ensureOk(response, "failed to create message schedule");
  const payload = await response.json();
  return payload.message_schedule as MessageSchedule;
}

export async function deleteMessageSchedule(
  host: string,
  token: string,
  scheduleId: string,
): Promise<MessageSchedule> {
  const response = await request(
    `${host}/api/message-schedules/${encodeURIComponent(scheduleId)}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to delete message schedule");
  const payload = await response.json();
  return payload.message_schedule as MessageSchedule;
}

// A recurring schedule keeps its next run. `held` means the session queued the
// message (Focus, a dialog, a restore, other text in its input).
export async function sendMessageScheduleNow(
  host: string,
  token: string,
  scheduleId: string,
): Promise<{ message_schedule: MessageSchedule; held: boolean }> {
  const response = await request(
    `${host}/api/message-schedules/${encodeURIComponent(scheduleId)}/send-now`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to send the scheduled message");
  return (await response.json()) as { message_schedule: MessageSchedule; held: boolean };
}

export async function clearMessageScheduleHistory(
  host: string,
  token: string,
  sessionId?: string,
): Promise<number> {
  const params = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const response = await request(
    `${host}/api/message-schedules/clear-history${params}`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to clear message schedule history");
  const payload = (await response.json()) as { removed?: number };
  return payload.removed ?? 0;
}

export async function fetchBoardChannels(
  host: string,
  token: string,
): Promise<BoardChannel[]> {
  const response = await request(`${host}/api/board`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch board channels");
  const payload = await response.json();
  return (payload.channels ?? []) as BoardChannel[];
}

export interface BoardChannelPage {
  entries: BoardEntry[];
  logTotal: number;
}

export async function fetchBoardChannel(
  host: string,
  token: string,
  channel: string,
  options: { limit?: number; before?: number } = {},
): Promise<BoardChannelPage> {
  const params = new URLSearchParams();
  if (options.limit !== undefined) {
    params.set("limit", String(options.limit));
  }
  if (options.before !== undefined) {
    params.set("before", String(options.before));
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  const response = await request(
    `${host}/api/board/${encodeURIComponent(channel)}${suffix}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to fetch board entries");
  const payload = await response.json();
  const entries = (payload.entries ?? []) as BoardEntry[];
  const logTotal =
    typeof payload.log_total === "number"
      ? payload.log_total
      : entries.filter((entry) => !entry.key).length;
  return { entries, logTotal };
}

export async function postBoardEntry(
  host: string,
  token: string,
  channel: string,
  body: { text: string; key?: string | null; metadata?: Record<string, unknown> },
): Promise<BoardEntry> {
  const response = await request(
    `${host}/api/board/${encodeURIComponent(channel)}`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        text: body.text,
        key: body.key ?? null,
        metadata: body.metadata ?? {},
      }),
    },
  );
  await ensureOk(response, "failed to post board entry");
  const payload = await response.json();
  return payload.entry as BoardEntry;
}

export async function clearBoardChannel(
  host: string,
  token: string,
  channel: string,
): Promise<number> {
  const response = await request(
    `${host}/api/board/${encodeURIComponent(channel)}/clear`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to clear board channel");
  const payload = (await response.json()) as { cleared?: number };
  return payload.cleared ?? 0;
}

export async function deleteBoardChannel(
  host: string,
  token: string,
  channel: string,
): Promise<number> {
  const response = await request(
    `${host}/api/board/${encodeURIComponent(channel)}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to delete board channel");
  const payload = (await response.json()) as { deleted?: number };
  return payload.deleted ?? 0;
}

export async function deleteBoardEntry(
  host: string,
  token: string,
  channel: string,
  entryId: number,
): Promise<void> {
  const response = await request(
    `${host}/api/board/${encodeURIComponent(channel)}/entries/${entryId}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to delete board entry");
}

export async function updateBoardEntry(
  host: string,
  token: string,
  channel: string,
  entryId: number,
  body: { text: string; metadata?: Record<string, unknown> },
): Promise<BoardEntry> {
  const response = await request(
    `${host}/api/board/${encodeURIComponent(channel)}/entries/${entryId}`,
    {
      method: "PATCH",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        text: body.text,
        metadata: body.metadata ?? {},
      }),
    },
  );
  await ensureOk(response, "failed to update board entry");
  const payload = await response.json();
  return payload.entry as BoardEntry;
}

// A 404 (endpoint unavailable) degrades to [] so the page runs in general mode
// instead of failing.
export async function fetchManagers(
  host: string,
  token: string,
): Promise<ManagerSummary[]> {
  const response = await request(`${host}/api/manager`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  if (response.status === 404) return [];
  await ensureOk(response, "failed to fetch managers");
  const payload = await response.json();
  return (payload.managers ?? []) as ManagerSummary[];
}

// Board cards come from this paged, filtered, sorted route (not /state).
export async function fetchManagerTickets(
  host: string,
  token: string,
  managerId: string,
  query: ManagerTicketListQuery,
  options: { limit?: number; cursor?: string | null } = {},
): Promise<ManagerTicketPage> {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  for (const state of query.state) params.append("state", state);
  for (const priority of query.priority) params.append("priority", priority);
  for (const scale of query.scale) params.append("scale", scale);
  params.set("sort", query.sort);
  params.set("direction", query.direction);
  if (options.limit !== undefined) params.set("limit", String(options.limit));
  if (options.cursor) params.set("cursor", options.cursor);
  const response = await request(
    `${host}/api/manager/${encodeURIComponent(managerId)}/tickets?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to fetch tickets");
  return (await response.json()) as ManagerTicketPage;
}

// Full manager state (config, tree, complete ticket list) — kept for config,
// the working-tree indicator, and the global Needs-you strip.
export async function fetchManagerState(
  host: string,
  token: string,
  managerId: string,
): Promise<ManagerStateResponse> {
  const response = await request(
    `${host}/api/manager/${encodeURIComponent(managerId)}/state`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to fetch manager state");
  return (await response.json()) as ManagerStateResponse;
}

export async function deleteSession(host: string, token: string, sessionId: string): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to delete session");
}

export async function approveSession(
  host: string,
  token: string,
  sessionId: string,
  decision: string,
  text?: string,
  approvalId?: string,
): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}/approve`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ decision, text, approval_id: approvalId }),
  });
  await ensureOk(response, "failed to send approval");
}

export async function approvePlan(
  host: string,
  token: string,
  sessionId: string,
  planItemId: string,
  decision: "accept" | "acceptForSession" | "decline" | "cancel",
  text?: string,
): Promise<SessionRecord> {
  const response = await request(`${host}/api/sessions/${sessionId}/approve-plan`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ plan_item_id: planItemId, decision, text }),
  });
  await ensureOk(response, "failed to approve plan");
  const body = await response.json();
  return body.session as SessionRecord;
}

export interface AskAnswerPayload {
  question: string;
  answer: string | null;
  notes?: string;
}

// Resolves to text the answer made the agent hand back unsent, if any.
export async function answerAskQuestion(
  host: string,
  token: string,
  sessionId: string,
  answer: string,
  toolUseId?: string,
  answers?: AskAnswerPayload[],
): Promise<string | null> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/answer-question`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        answer,
        tool_use_id: toolUseId,
        answers,
      }),
    },
  );
  await ensureOk(response, "failed to send answer");
  const body = (await response.json()) as { returned_input?: string | null };
  return body.returned_input ?? null;
}

export async function cancelAskQuestion(
  host: string,
  token: string,
  sessionId: string,
  toolUseId: string,
): Promise<void> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/cancel-question`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ tool_use_id: toolUseId }),
    },
  );
  await ensureOk(response, "failed to cancel question");
}

export async function sendInput(
  host: string,
  token: string,
  sessionId: string,
  text: string,
  command?: SessionCommandInvocation,
  attachments?: string[],
  // Recorded on the message's event; a repeat of a delivered one is not sent again.
  clientId?: string,
): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}/input`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      text,
      submit: true,
      command,
      attachments: attachments?.length ? attachments : undefined,
      client_id: clientId,
    }),
  });
  await ensureOk(response, "failed to send input");
}

// Runs a shell command for the human in the session, as the agent's own `!` does.
// The reply comes once the agent has accepted it, not when it ends.
export async function runShell(
  host: string,
  token: string,
  sessionId: string,
  command: string,
  clientId?: string,
): Promise<void> {
  const response = await request(`${host}/api/sessions/${sessionId}/shell`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ command, client_id: clientId }),
  });
  await ensureOk(response, "failed to run the command");
}

export async function uploadAttachment(
  host: string,
  token: string,
  sessionId: string,
  file: File,
  options: { pin?: boolean } = {},
): Promise<AttachmentSpec> {
  const body = new FormData();
  body.append("file", file, file.name);
  // Reply attachments are pinned at upload so the orphan sweep can't reap
  // them before the requesting session reads them back.
  if (options.pin) {
    body.append("pin", "true");
  }
  const response = await request(
    `${host}/api/sessions/${sessionId}/attachments`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body,
    },
  );
  await ensureOk(response, "failed to upload attachment");
  return (await response.json()) as AttachmentSpec;
}

// Every attachment stored for a session, newest first — backs the files
// manager.
export async function fetchSessionAttachments(
  host: string,
  token: string,
  sessionId: string,
): Promise<SessionAttachment[]> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/attachments`,
    {
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to list attachments");
  return (await response.json()) as SessionAttachment[];
}

// Delete every attachment stored for a session ("Delete all").
export async function deleteAllAttachments(
  host: string,
  token: string,
  sessionId: string,
): Promise<void> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/attachments`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to delete attachments");
}

// Free a server-side attachment blob. Used when a pending attachment is
// removed from the composer before it is sent, so eager uploads don't orphan.
export async function deleteAttachment(
  host: string,
  token: string,
  sessionId: string,
  attachmentId: string,
  // Lets the request outlive a page that is going away.
  { keepalive }: { keepalive?: boolean } = {},
): Promise<void> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/attachments/${attachmentId}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
      keepalive,
    },
  );
  // A 404 means it's already gone — fine for a best-effort cleanup.
  if (!response.ok && response.status !== 404) {
    await ensureOk(response, "failed to delete attachment");
  }
}

export interface WorkspaceTreeEntry {
  name: string;
  kind: "file" | "dir" | "symlink";
  size: number;
  mtime: number;
}

export interface WorkspaceTreePage {
  root: { cwd: string; worktreePath: string | null };
  path: string;
  entries: WorkspaceTreeEntry[];
  truncated: boolean;
  overflow: number | null;
}

export interface WorkspaceFile {
  path: string;
  size: number;
  mtime: number;
  truncated: boolean;
  binary: boolean;
  content: string | null;
  encoding?: string;
}

export async function fetchWorkspaceTree(
  host: string,
  token: string,
  sessionId: string,
  relPath = "",
  opts: {
    offset?: number;
    limit?: number;
    namePrefix?: string;
    signal?: AbortSignal;
  } = {},
): Promise<WorkspaceTreePage> {
  const params = new URLSearchParams();
  if (relPath) params.set("path", relPath);
  if (opts.offset) params.set("offset", String(opts.offset));
  if (opts.limit) params.set("limit", String(opts.limit));
  if (opts.namePrefix) params.set("name_prefix", opts.namePrefix);
  const suffix = params.size ? `?${params.toString()}` : "";
  const response = await request(
    `${host}/api/sessions/${sessionId}/workspace/tree${suffix}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: opts.signal,
    },
  );
  await ensureOk(response, "failed to fetch workspace tree");
  const payload = await response.json();
  const rootRaw = payload.root ?? {};
  return {
    root: {
      cwd: typeof rootRaw.cwd === "string" ? rootRaw.cwd : "",
      worktreePath: typeof rootRaw.worktree_path === "string" ? rootRaw.worktree_path : null,
    },
    path: typeof payload.path === "string" ? payload.path : "",
    entries: Array.isArray(payload.entries) ? (payload.entries as WorkspaceTreeEntry[]) : [],
    truncated: Boolean(payload.truncated),
    overflow: typeof payload.overflow === "number" ? payload.overflow : null,
  };
}

export interface WorkspaceResolve {
  path: string;
  kind: "file" | "dir";
}

// Resolve an absolute or base-relative path to its canonical workspace-relative
// path and kind. Used to turn an agent-printed filesystem path in the transcript
// into something the preview/tree can open. Rejects (throws) paths outside the
// workspace or on the denylist.
export async function resolveWorkspacePath(
  host: string,
  token: string,
  sessionId: string,
  path: string,
): Promise<WorkspaceResolve> {
  const params = new URLSearchParams({ path });
  const response = await request(
    `${host}/api/sessions/${sessionId}/workspace/resolve?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to resolve workspace path");
  const payload = await response.json();
  return {
    path: typeof payload.path === "string" ? payload.path : "",
    kind: payload.kind === "dir" ? "dir" : "file",
  };
}

export async function fetchWorkspaceFile(
  host: string,
  token: string,
  sessionId: string,
  relPath: string,
): Promise<WorkspaceFile> {
  const params = new URLSearchParams({ path: relPath });
  const response = await request(
    `${host}/api/sessions/${sessionId}/workspace/file?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to fetch workspace file");
  return (await response.json()) as WorkspaceFile;
}

// Authenticated URL for a workspace file served inline (used by <img> and
// "Open raw" links). Token rides as a query param — same pattern as
// attachmentUrl — because <img>/<a> cannot send an Authorization header.
export function workspaceRawUrl(
  host: string,
  token: string,
  sessionId: string,
  relPath: string,
): string {
  return `${host}/api/sessions/${sessionId}/workspace/file?path=${encodeURIComponent(relPath)}&raw=1&token=${encodeURIComponent(token)}`;
}

export interface WorkspaceGitFileStatus {
  path: string;
  oldPath: string | null;
  // The two porcelain columns. A space means unmodified in that area.
  indexStatus: string;
  worktreeStatus: string;
  untracked: boolean;
}

export interface WorkspaceGitStatus {
  enabled: boolean;
  branch: string | null;
  detached: boolean;
  files: WorkspaceGitFileStatus[];
}

export async function fetchWorkspaceGitStatus(
  host: string,
  token: string,
  sessionId: string,
): Promise<WorkspaceGitStatus> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/workspace/git/status`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to fetch git status");
  const payload = await response.json();
  const filesRaw = Array.isArray(payload.files) ? payload.files : [];
  return {
    enabled: Boolean(payload.enabled),
    branch: typeof payload.branch === "string" ? payload.branch : null,
    detached: payload.detached === true,
    files: filesRaw.map(
      (entry: Record<string, unknown>): WorkspaceGitFileStatus => ({
        path: typeof entry.path === "string" ? entry.path : "",
        oldPath: typeof entry.old_path === "string" ? entry.old_path : null,
        indexStatus: typeof entry.index_status === "string" ? entry.index_status : " ",
        worktreeStatus:
          typeof entry.worktree_status === "string" ? entry.worktree_status : " ",
        untracked: entry.untracked === true,
      }),
    ),
  };
}

export async function fetchWorkspaceGitDiff(
  host: string,
  token: string,
  sessionId: string,
  relPath: string,
  staged = false,
): Promise<EventDiffPreview | null> {
  const params = new URLSearchParams({ path: relPath });
  if (staged) params.set("staged", "1");
  const response = await request(
    `${host}/api/sessions/${sessionId}/workspace/git/diff?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  await ensureOk(response, "failed to fetch git diff");
  return parseDiffPreviewPayload(await response.json());
}

export interface WorkspaceFindMatch {
  path: string;
  kind: "file" | "dir";
}

export interface WorkspaceFindResult {
  matches: WorkspaceFindMatch[];
  truncated: boolean;
}

// Fuzzy file finder ("Go to file"). The backend lists candidates via git (or a
// capped filesystem walk outside a repo), subsequence-matches `q`, and returns
// the top-ranked paths.
export async function fetchWorkspaceFind(
  host: string,
  token: string,
  sessionId: string,
  q: string,
  limit?: number,
  signal?: AbortSignal,
): Promise<WorkspaceFindResult> {
  const params = new URLSearchParams({ q });
  if (limit) params.set("limit", String(limit));
  const payload = await readWorkspaceFind(host, token, sessionId, "find", params, signal);
  return parseWorkspaceFind(payload);
}

export interface WorkspaceFindIgnoredResult extends WorkspaceFindResult {
  // The listing of ignored files stopped at its cap, so some were not searched.
  capped: boolean;
}

// The same search over the files git ignores. Asks that carry the same `listing`
// share one listing of them.
export async function fetchWorkspaceFindIgnored(
  host: string,
  token: string,
  sessionId: string,
  q: string,
  listing: string,
  signal?: AbortSignal,
): Promise<WorkspaceFindIgnoredResult> {
  const params = new URLSearchParams({ q, listing });
  const payload = await readWorkspaceFind(host, token, sessionId, "find/ignored", params, signal);
  return { ...parseWorkspaceFind(payload), capped: Boolean(payload.capped) };
}

async function readWorkspaceFind(
  host: string,
  token: string,
  sessionId: string,
  route: string,
  params: URLSearchParams,
  signal?: AbortSignal,
): Promise<Record<string, unknown>> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/workspace/${route}?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal,
    },
  );
  await ensureOk(response, "failed to search workspace");
  return (await response.json()) as Record<string, unknown>;
}

function parseWorkspaceFind(payload: Record<string, unknown>): WorkspaceFindResult {
  const matchesRaw = Array.isArray(payload.matches) ? payload.matches : [];
  return {
    matches: matchesRaw
      .map(
        (entry: Record<string, unknown>): WorkspaceFindMatch => ({
          path: typeof entry.path === "string" ? entry.path : "",
          kind: entry.kind === "dir" ? "dir" : "file",
        }),
      )
      .filter((match: WorkspaceFindMatch) => match.path),
    truncated: Boolean(payload.truncated),
  };
}

// Authenticated URL for an uploaded attachment. The token rides as a query
// param because <img>/<a> can't send an Authorization header (mirrors the
// WebSocket endpoints).
export function attachmentUrl(
  host: string,
  token: string,
  sessionId: string,
  attachmentId: string,
): string {
  return `${host}/api/sessions/${sessionId}/attachments/${attachmentId}?token=${encodeURIComponent(token)}`;
}

export type ThumbnailSize = 256 | 640 | 1280;

// A picture's thumbnail: cut from its top left to a ratio within 0.42 and 5, its longest side at most
// `size`. A 404 means there is none, and the original stands in.
export function attachmentThumbnailUrl(
  host: string,
  token: string,
  sessionId: string,
  attachmentId: string,
  size: ThumbnailSize,
): string {
  return `${host}/api/sessions/${sessionId}/attachments/${attachmentId}/thumbnail?size=${size}&token=${encodeURIComponent(token)}`;
}

export interface AttachmentPreview {
  filename: string;
  mime: string;
  size: number;
  binary: boolean;
  truncated: boolean;
  content: string | null;
  content_bytes: number;
}

// A bounded text prefix of a stored attachment, read with the bearer header.
// `maxBytes` overrides the server's limit, up to 200 KB.
export async function fetchAttachmentPreview(
  host: string,
  token: string,
  sessionId: string,
  attachmentId: string,
  opts: { signal?: AbortSignal; maxBytes?: number } = {},
): Promise<AttachmentPreview> {
  const query = opts.maxBytes === undefined ? "" : `?max_bytes=${opts.maxBytes}`;
  const response = await request(
    `${host}/api/sessions/${sessionId}/attachments/${attachmentId}/preview${query}`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: opts.signal,
    },
  );
  await ensureOk(response, "failed to fetch attachment preview");
  return (await response.json()) as AttachmentPreview;
}

interface SocketHandlers {
  onMessage: (message: SessionEnvelope) => void;
  onAuthFailure?: () => void;
  onOpen?: () => void;
  onClose?: (event: CloseEvent) => void;
}

function openSocket(host: string, token: string, path: string, handlers: SocketHandlers): WebSocket {
  const socket = new WebSocket(`${host.replace(/^http/, "ws")}${path}`);
  socket.onmessage = (event) => {
    handlers.onMessage(JSON.parse(event.data) as SessionEnvelope);
  };
  socket.onopen = () => {
    void syncServerClock(host);
    handlers.onOpen?.();
  };
  socket.onclose = (event) => {
    if (event.code === 4401) {
      tokenRefused(token, host);
      handlers.onAuthFailure?.();
      return;
    }
    handlers.onClose?.(event);
  };
  return socket;
}

export function connectSessionsSocket(
  host: string,
  token: string,
  onMessage: (message: SessionEnvelope) => void,
  onAuthFailure?: () => void,
  extra: { onOpen?: () => void; onClose?: (event: CloseEvent) => void } = {},
): WebSocket {
  const path = `/ws/sessions?token=${encodeURIComponent(token)}`;
  return openSocket(host, token, path, { onMessage, onAuthFailure, ...extra });
}

export function connectSessionSocket(
  host: string,
  token: string,
  sessionId: string,
  onMessage: (message: SessionEnvelope) => void,
  onAuthFailure?: () => void,
  extra: { onOpen?: () => void; onClose?: (event: CloseEvent) => void } = {},
): WebSocket {
  const path = `/ws/sessions/${sessionId}?token=${encodeURIComponent(token)}`;
  return openSocket(host, token, path, { onMessage, onAuthFailure, ...extra });
}

export interface InboxListPage {
  items: InboxItem[];
  hasMore: boolean;
  cursor: string | null;
}

export interface InboxBlockSubmit {
  answer?: InboxQuestionAnswer | InboxApprovalAnswer | null;
  reply?: { notes?: string | null; attachments?: InboxAttachmentRef[] } | null;
}

export async function fetchInboxList(
  host: string,
  token: string,
  options: { status?: InboxStatus; q?: string; limit?: number; cursor?: string | null } = {},
): Promise<InboxListPage> {
  const params = new URLSearchParams();
  if (options.status) params.set("status", options.status);
  if (options.q) params.set("q", options.q);
  if (options.limit !== undefined) params.set("limit", String(options.limit));
  if (options.cursor) params.set("cursor", options.cursor);
  const suffix = params.size ? `?${params.toString()}` : "";
  const response = await request(`${host}/api/inbox${suffix}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch inbox");
  const payload = await response.json();
  return {
    items: (payload.items ?? []) as InboxItem[],
    hasMore: Boolean(payload.has_more),
    cursor: (payload.cursor as string | null) ?? null,
  };
}

export async function fetchInboxItem(
  host: string,
  token: string,
  id: string,
): Promise<InboxItem> {
  const response = await request(`${host}/api/inbox/${id}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch inbox item");
  const payload = await response.json();
  return payload.item as InboxItem;
}

export async function fetchPendingAsks(
  host: string,
  token: string,
  signal?: AbortSignal,
): Promise<PendingAsksSnapshot> {
  const response = await request(`${host}/api/pending-asks`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal,
  });
  await ensureOk(response, "failed to fetch pending asks");
  return (await response.json()) as PendingAsksSnapshot;
}

export async function fetchInboxUnresolvedCount(
  host: string,
  token: string,
): Promise<number> {
  const response = await request(`${host}/api/inbox/unresolved-count`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  await ensureOk(response, "failed to fetch inbox count");
  const payload = (await response.json()) as { unresolved_count?: number };
  return payload.unresolved_count ?? 0;
}

export async function submitInboxBlock(
  host: string,
  token: string,
  id: string,
  blockId: string,
  body: InboxBlockSubmit,
): Promise<InboxItem> {
  const response = await request(`${host}/api/inbox/${id}/blocks/${blockId}`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  await ensureOk(response, "failed to submit inbox reply");
  const payload = await response.json();
  return payload.item as InboxItem;
}

export async function markInboxRead(
  host: string,
  token: string,
  id: string,
): Promise<InboxItem> {
  const response = await request(`${host}/api/inbox/${id}/read`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to mark inbox item read");
  const payload = await response.json();
  return payload.item as InboxItem;
}

export async function deleteInboxItem(
  host: string,
  token: string,
  id: string,
): Promise<void> {
  const response = await request(`${host}/api/inbox/${id}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to delete inbox item");
}

// Batch delete a set of items; returns the ids that actually existed and were
// removed (the server ignores unknown ids). Live clients also receive one
// inbox_update {deleted} frame per removed id.
export async function batchDeleteInboxItems(
  host: string,
  token: string,
  ids: string[],
): Promise<string[]> {
  const response = await request(`${host}/api/inbox/batch-delete`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ item_ids: ids }),
  });
  await ensureOk(response, "failed to delete inbox items");
  const payload = (await response.json()) as { deleted_ids?: string[] };
  return payload.deleted_ids ?? [];
}

// Empty the resolved folder: removes every resolved item server-side,
// regardless of what the client has loaded. Returns the removed ids.
export async function deleteResolvedInboxItems(
  host: string,
  token: string,
): Promise<string[]> {
  const response = await request(`${host}/api/inbox/delete-resolved`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  await ensureOk(response, "failed to delete resolved inbox items");
  const payload = (await response.json()) as { deleted_ids?: string[] };
  return payload.deleted_ids ?? [];
}

export function connectInboxSocket(
  host: string,
  token: string,
  id: string,
  onMessage: (message: SessionEnvelope) => void,
  onAuthFailure?: () => void,
  extra: { onOpen?: () => void; onClose?: (event: CloseEvent) => void } = {},
): WebSocket {
  const path = `/ws/inbox/${id}?token=${encodeURIComponent(token)}`;
  return openSocket(host, token, path, { onMessage, onAuthFailure, ...extra });
}

interface TerminalSocketHandlers {
  onChunk: (text: string) => void;
  // Fixed-grid (emulated) panes own their geometry server-side and announce
  // it out of band as a ``{type:"size"}`` JSON frame, since xterm ignores
  // in-band resize ops. The client applies it via term.resize() so its grid
  // matches the cell-positioned stream.
  onResize?: (cols: number, rows: number) => void;
  // Version-2 servers send a ``{type:"appearance"}`` frame before the seed so
  // the pane selects the light/dark surface matching the agent's TUI theme.
  // Applied synchronously here (in an earlier message handler than the seed),
  // so no acknowledgement is needed.
  onAppearance?: (appearance: "light" | "dark") => void;
  onAuthFailure?: () => void;
  // Backend sends 4410 when the underlying tmux pane has exited. The
  // user has to click Reconnect explicitly; we don't auto-retry.
  onSessionExited?: () => void;
  onOpen?: () => void;
  onClose?: (event: CloseEvent) => void;
}

export function connectTerminalSocket(
  host: string,
  token: string,
  sessionId: string,
  handlers: TerminalSocketHandlers,
): WebSocket {
  const url = `${host.replace(/^http/, "ws")}/ws/sessions/${sessionId}/terminal?token=${encodeURIComponent(token)}`;
  const socket = new WebSocket(url);
  socket.onmessage = (event) => {
    if (typeof event.data !== "string") return;
    const frame = parseTerminalFrame(event.data);
    if (frame.kind === "size") handlers.onResize?.(frame.cols, frame.rows);
    else if (frame.kind === "appearance") handlers.onAppearance?.(frame.appearance);
    else handlers.onChunk(frame.text);
  };
  socket.onopen = () => {
    handlers.onOpen?.();
  };
  socket.onclose = (event) => {
    if (event.code === 4401) {
      tokenRefused(token, host);
      handlers.onAuthFailure?.();
      return;
    }
    if (event.code === 4410) {
      handlers.onSessionExited?.();
      return;
    }
    handlers.onClose?.(event);
  };
  return socket;
}

export function isAuthError(error: unknown): error is AuthError {
  return error instanceof AuthError;
}

// A telemetry endpoint returns 404 with this detail while the feature is
// disabled. `ensureOk` surfaces the detail as the Error message, so the
// `/telemetry` page can recognize a disabled-state 404 (e.g. a setting that
// changed between the `/api/me` capability fetch and a telemetry request during
// a backend restart) and fall back to its disabled view rather than an outage.
// The prefix is set by `require_telemetry_enabled()` in backend/.../api.py and
// pinned by test_telemetry_opt_in's 404-detail assertions — keep them in sync.
export function isTelemetryDisabledError(error: unknown): boolean {
  return (
    error instanceof Error &&
    !(error instanceof AuthError) &&
    error.message.toLowerCase().startsWith("telemetry is disabled")
  );
}

export async function forkSideQuestion(
  host: string,
  token: string,
  sessionId: string,
  sqid: string,
): Promise<SessionRecord> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/side-questions/${sqid}/fork`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to fork side question");
  const body = await response.json();
  return body.session as SessionRecord;
}

export async function dismissSideQuestion(
  host: string,
  token: string,
  sessionId: string,
  sqid: string,
): Promise<void> {
  const response = await request(
    `${host}/api/sessions/${sessionId}/side-questions/${sqid}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    },
  );
  await ensureOk(response, "failed to dismiss side question");
}

async function ensureOk(response: Response, fallbackMessage: string): Promise<void> {
  if (response.ok) {
    return;
  }
  const { detail, sessionId, ...names } = await readErrorBody(response);
  if (response.status === 401) {
    throw new AuthError(detail ?? "session expired");
  }
  throw new ApiError(detail ?? fallbackMessage, response.status, sessionId, names);
}

async function readErrorBody(response: Response): Promise<{ detail: string | null; sessionId: string | null } & RefusalNames> {
  try {
    const payload = (await response.json()) as {
      detail?: unknown;
      session_id?: string | null;
      code?: RefusalCode | null;
      launch_target_id?: string | null;
    };
    return {
      // A request that fails validation lists its faults, which are not words for a person.
      detail: typeof payload.detail === "string" ? payload.detail : null,
      sessionId: payload.session_id ?? null,
      code: payload.code,
      launchTargetId: payload.launch_target_id,
    };
  } catch {
    return { detail: null, sessionId: null };
  }
}
