import { answerAskQuestion, ApiError, approvePlan, approveSession, type AskAnswerPayload } from "./api";
import { FILE_EDIT_TOOLS, normalizeToolName, toolFilePath } from "./events";
import { toggleSelection } from "./session/askQuestion";
import { keepReturnedInput } from "./session/returnedInput";
import { subagentTaskTitle } from "./session/approvals";
import { subagentKind } from "./session/toolPresentation";
import type { ShownTitle } from "./session/summary";
import {
  shownPlan,
  dialogNotes,
  shownRequest,
  titlingSummary,
  unconfirmedScreenDialog,
  type AskSession,
  type ShownRequest,
} from "./session/wholeRequest";
import type {
  EventRecord,
  PendingApprovalAsk,
  PendingAsk,
  PendingAskOption,
  PendingAskPrompt,
  PendingPlanAsk,
  PendingQuestionAsk,
} from "./types";

// ─── Questions ───

// An option the agent recommends carries a trailing "(Recommended)" marker.
const RECOMMENDED_SUFFIX = /\s*\(recommended\)\s*$/i;

export function isRecommendedLabel(label: string): boolean {
  return RECOMMENDED_SUFFIX.test(label);
}

// The recommended flag carries the marker, so the label drops it.
export function stripRecommendedSuffix(label: string): string {
  return label.replace(RECOMMENDED_SUFFIX, "").trim() || label;
}

// Labels are the options' own text, "(Recommended)" included.
export interface PromptPick {
  labels: string[];
  other: string;
}

const EMPTY_PICK: PromptPick = { labels: [], other: "" };

export function emptyPicks(prompts: PendingAskPrompt[]): PromptPick[] {
  return prompts.map(() => EMPTY_PICK);
}

export function toggleOption(pick: PromptPick, label: string, multiSelect: boolean): PromptPick {
  return { ...pick, labels: toggleSelection(pick.labels, label, multiSelect) };
}

// A lone single-select question is answered by tapping an option, so a tap
// always sends it, a second tap after a failed send included.
export function tapOption(
  prompts: PendingAskPrompt[],
  picks: PromptPick[],
  index: number,
  label: string,
): { picks: PromptPick[]; send: boolean } {
  const prompt = prompts[index];
  const lone = prompts.length === 1 && !prompt.multi_select;
  const next = lone ? { labels: [label], other: "" } : toggleOption(picks[index], label, prompt.multi_select);
  return { picks: picks.map((pick, i) => (i === index ? next : pick)), send: lone };
}

// A lone prompt shows Send when an option tap does not send it.
export function showsSend(prompt: PendingAskPrompt, pick: PromptPick): boolean {
  return prompt.multi_select || pick.other.trim() !== "";
}

// A multi-select prompt shows every option; otherwise a cut list keeps the
// recommended answer in view.
export function visibleOptions(
  prompt: PendingAskPrompt,
  limit: number | undefined,
  expanded: boolean,
): { shown: PendingAskOption[]; limited: boolean } {
  const limited = limit !== undefined && !prompt.multi_select && !expanded && prompt.options.length > limit;
  if (!limited) return { shown: prompt.options, limited };
  const ordered = [...prompt.options].sort((a, b) => Number(b.recommended) - Number(a.recommended));
  return { shown: ordered.slice(0, limit), limited };
}

function pickValues(pick: PromptPick): string[] {
  const other = pick.other.trim();
  return other ? [...pick.labels, other] : pick.labels;
}

// Every prompt answered, by an option or by text.
export function isAnswerable(prompts: PendingAskPrompt[], picks: PromptPick[]): boolean {
  return prompts.length > 0 && prompts.every((_, index) => pickValues(picks[index] ?? EMPTY_PICK).length > 0);
}

export interface BuiltAnswer {
  // The `"question"="answer"` form Claude Code reads, joined across prompts.
  text: string;
  answers: AskAnswerPayload[];
}

// Selected labels and the Other text join with ", " into one answer per prompt.
export function buildAnswer(prompts: PendingAskPrompt[], picks: PromptPick[]): BuiltAnswer | null {
  if (!isAnswerable(prompts, picks)) return null;
  const answers = prompts.map((prompt, index) => ({
    question: prompt.question,
    answer: pickValues(picks[index] ?? EMPTY_PICK).join(", "),
  }));
  return {
    text: answers.map((entry) => `"${entry.question}"="${entry.answer}"`).join(", "),
    answers,
  };
}

// ─── Approvals and plans ───

// A queue decides one request at a time: a wider grant's scope is not on screen.
export type Decision = "accept" | "decline";

export interface DecisionAction {
  // The id sent to the approve endpoint, which every agent takes.
  decision: Decision;
  label: string;
}

const DECISION_ACTIONS: readonly DecisionAction[] = [
  { decision: "accept", label: "Approve" },
  { decision: "decline", label: "Decline" },
];

// The whole of what the ask carries is checked, so a new field is scanned too.
const askSummaryTitle = (ask: PendingAsk, cwd: string): string | null =>
  ask.kind === "approval" ? titlingSummary({ ...ask.approval }, cwd) : null;

export interface AskTitle extends ShownTitle {
  // The kind of subagent a summary-titled task asks for.
  agentType: string | null;
}

// A subagent task approval's kind of subagent, or null for any other tool.
const askedTask = ({ tool_name, tool_input }: PendingApprovalAsk["approval"]): { agentType: string | null } | null => {
  const tool = normalizeToolName(tool_name);
  return tool === "Task" || tool === "Agent" ? { agentType: subagentKind(tool_input) } : null;
};

// The title every list and detail gives an ask. A detail passes its request: the ask's
// strings are cut, so only the whole request shows every reason not to take the summary.
export function askTitle(ask: PendingAsk, cwd: string, request?: ApprovalRequest): AskTitle {
  const summary = ask.kind === "approval" && request?.status === "ready" ? request.summary : askSummaryTitle(ask, cwd);
  if (ask.kind !== "approval" || summary === null) return { text: ask.title, marked: false, agentType: null };
  return { text: summary, marked: true, agentType: askedTask(ask.approval)?.agentType ?? null };
}

export type ApprovalPreview = { kind: "command"; text: string } | { kind: "path"; path: string } | null;

// What a tool approval is about: the shell command, or the file being edited.
export function askPreview(ask: PendingApprovalAsk | PendingPlanAsk, cwd: string): ApprovalPreview {
  if (ask.kind !== "approval") return null;
  const { approval } = ask;
  const tool = normalizeToolName(approval.tool_name);
  const input = approval.tool_input;
  if (tool === "Bash" && typeof input?.command === "string" && input.command) {
    return { kind: "command", text: input.command };
  }
  const path = tool && FILE_EDIT_TOOLS.has(tool) ? toolFilePath(input) : null;
  if (path) return { kind: "path", path };
  // A summary takes the title, so the command it replaces stays in view here.
  const command = askSummaryTitle(ask, cwd) === null ? null : input?.command;
  return typeof command === "string" && command ? { kind: "command", text: command } : null;
}

// An ask's body as a row or card words it: a summary-titled subagent task's own body
// would repeat the title.
export function askBodyLine(ask: PendingAsk, cwd: string): string | null {
  const task = ask.kind === "approval" && askSummaryTitle(ask, cwd) !== null ? askedTask(ask.approval) : null;
  return task ? subagentTaskTitle("", task.agentType) : ask.body;
}

// The first lines of a plan with the markdown marks off, for a card.
export function planPreview(text: string, maxLines = 3): string {
  return text
    .split("\n")
    .map((line) => line.replace(/^[#>\s]+/, "").replace(/[*`]/g, "").trim())
    .filter(Boolean)
    .slice(0, maxLines)
    .join("\n");
}

export interface DecisionView {
  actions: readonly DecisionAction[];
  supportsNote: boolean;
  // The full plan, for a plan approval.
  planBody: string | null;
}

export function decisionView(ask: PendingApprovalAsk | PendingPlanAsk): DecisionView {
  if (ask.kind === "approval") {
    return { actions: DECISION_ACTIONS, supportsNote: ask.approval.supports_note, planBody: null };
  }
  return { actions: DECISION_ACTIONS, supportsNote: ask.plan.supports_note, planBody: ask.plan.text };
}

// What a row or card lists whole beside its actions: a command or question of a few
// short lines.
const LISTED_MAX_LENGTH = 160;
const LISTED_MAX_LINES = 3;

export const fitsListing = (text: string) =>
  text.length <= LISTED_MAX_LENGTH && text.split("\n").length <= LISTED_MAX_LINES;

// All a shell call may carry for a row to decide it.
const INLINE_INPUT = new Set(["command", "description", "timeout", "run_in_background"]);
// All a command decided on a row may hold: printable ASCII, line breaks and tabs.
// Anything else may read other than it runs.
const PLAIN_COMMAND = /^[\x20-\x7e\n\t]*$/;

// The command a row or card takes a decision on, or null: a shell call whose input the
// ask carries whole, with nothing else of consequence and no note from the agent's
// prompt, and whose command lists whole.
// `fromScreen` is `readsDialogsFromScreen` of the ask's session.
export function inlineCommand(ask: PendingAsk, fromScreen: boolean): string | null {
  if (ask.kind !== "approval" || unconfirmedScreenDialog(ask.approval, fromScreen)) return null;
  const { tool_name: tool, tool_input: input, tool_input_truncated: cut } = ask.approval;
  if (normalizeToolName(tool) !== "Bash" || !input || cut || dialogNotes(ask.approval).length > 0) return null;
  if (!Object.keys(input).every((key) => INLINE_INPUT.has(key))) return null;
  const { command } = input;
  if (typeof command !== "string" || command.trim() === "" || !PLAIN_COMMAND.test(command)) return null;
  return fitsListing(command) ? command : null;
}

// A pending approval's request event, as read from the transcript.
export type RequestRead = EventRecord | "missing" | "failed";

export type ApprovalRequest = { status: "loading" } | { status: "failed" } | ({ status: "ready" } & ShownRequest);

// A plan from Waypoint's own plan mode has no call, and no dialog, behind it.
const isOwnPlan = (ask: PendingPlanAsk) => ask.plan.resolve_via === "approve_plan";

// Whether the approval is decided only at the terminal. `fromScreen` is
// `readsDialogsFromScreen` of the ask's session.
export function needsTerminal(ask: PendingApprovalAsk | PendingPlanAsk, fromScreen: boolean): boolean {
  if (ask.kind === "approval") return unconfirmedScreenDialog(ask.approval, fromScreen);
  return !isOwnPlan(ask) && unconfirmedScreenDialog(ask.plan, fromScreen);
}

// A request is shown from its transcript. A plan's text travels in its ask, and is all
// of one from Waypoint's own plan mode.
export function approvalRequest(
  ask: PendingApprovalAsk | PendingPlanAsk,
  read: RequestRead | null,
  session: AskSession,
): ApprovalRequest {
  if (ask.kind === "plan_approval" && isOwnPlan(ask)) return { status: "ready", ...shownPlan(ask.plan.text) };
  if (read === null) return { status: "loading" };
  if (typeof read === "string") return { status: "failed" };
  const shown = shownRequest(read, session);
  if (ask.kind !== "plan_approval" || shown.unverified) return { status: "ready", ...shown };
  const { body, whole, lockNote } = shownPlan(ask.plan.text);
  return { status: "ready", ...shown, body, whole, lockNote };
}

// ─── Responding ───

export const NOT_READY_MESSAGE = "The agent isn't ready for a reply yet. Try again in a moment.";

// A reply sent right after a question appears can hit a session that is still
// opening its dialog: 409 "the session is waiting on a dialog" or "the agent is
// not ready for a reply". Other conflicts (a session that is not running, an
// operation already in progress) are real answers and are not retried.
const NOT_READY_DETAIL = /not ready|waiting on a dialog/i;

export function isAgentNotReady(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && NOT_READY_DETAIL.test(error.message);
}

export interface RetryOptions {
  attempts?: number;
  delayMs?: number;
  sleep?: (ms: number) => Promise<void>;
  // Called before each wait, so the UI can say it is retrying.
  onRetry?: () => void;
}

const defaultSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

// Retries while the agent is not ready, about 3 s in all, then rethrows.
export async function retryWhileNotReady<T>(run: () => Promise<T>, options: RetryOptions = {}): Promise<T> {
  const { attempts = 5, delayMs = 700, sleep = defaultSleep, onRetry } = options;
  for (let attempt = 1; ; attempt += 1) {
    try {
      return await run();
    } catch (error) {
      if (!isAgentNotReady(error) || attempt >= attempts) throw error;
      onRetry?.();
      await sleep(delayMs);
    }
  }
}

export function answerQuestion(
  host: string,
  token: string,
  ask: PendingQuestionAsk,
  picks: PromptPick[],
  retry: RetryOptions = {},
): Promise<void> {
  const built = buildAnswer(ask.question.questions, picks);
  if (!built) return Promise.reject(new Error("nothing to send"));
  return retryWhileNotReady(
    () =>
      keepReturnedInput(
        host,
        ask.session_id,
        answerAskQuestion(host, token, ask.session_id, built.text, ask.question.tool_use_id, built.answers),
      ),
    retry,
  );
}

// A tool approval goes to approve; a plan to approve or approve-plan as its
// `resolve_via` names.
export function decideAsk(
  host: string,
  token: string,
  ask: PendingApprovalAsk | PendingPlanAsk,
  decision: Decision,
  note: string | undefined,
  retry: RetryOptions = {},
): Promise<void> {
  const text = note?.trim() || undefined;
  const send = async () => {
    if (ask.kind === "approval") {
      await approveSession(host, token, ask.session_id, decision, text, ask.approval.approval_id);
    } else if (ask.plan.resolve_via === "approve_plan") {
      await approvePlan(host, token, ask.session_id, ask.plan.plan_id, decision, text);
    } else {
      await approveSession(host, token, ask.session_id, decision, text, ask.plan.plan_id);
    }
  };
  return retryWhileNotReady(send, retry);
}
