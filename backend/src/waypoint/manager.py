"""Waypoint Manager state machine: the durable, DB-backed per-project ticket
scheduler behind ``waypoint manager``.

Two concerns live here:

* The **pure state machine** — the transition table (``_ADJACENCY``), the
  legality/guard checks (:func:`apply_transition`), the server-enforced
  scheduler invariants (:func:`check_invariants`), and the re-anchor policy
  (:func:`compute_next`). These are functions over an in-memory ticket set with
  no I/O, so they are testable without a database.
* :class:`ManagerManager` — CRUD orchestration over storage that wires the pure
  logic to persistence (version-checked writes) and maps every rejection to
  ``HTTPException(409)`` (mirroring ``PresetManager``).

The transition is keyed by *target state* (matching the RFC CLI
``ticket transition --to <state>``); the table is the ``from -> {to}`` adjacency
and per-edge guards/meta encode the RFC's events. Where the RFC labels two
events with one ``(from, to)`` pair (reject vs latency-timeout into
``abandoned``; done vs partial into ``review_requested``), the distinction rides
in ``reason``/meta, not a separate table key.
"""

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status

from waypoint.schemas import (
    InboxStatus,
    ManagerConfig,
    ManagerInitRequest,
    ManagerNextResponse,
    ManagerRecommendedAction,
    ManagerReconcileReport,
    ManagerStateResponse,
    ManagerSummary,
    ManagerTicket,
    ManagerTicketListQuery,
    ManagerTicketPage,
    ManagerTicketScale,
    ManagerTicketSort,
    ManagerTicketState,
    ManagerTicketSummary,
    ManagerTicketTransitions,
    ManagerTreeState,
    ReconcileDeadLead,
    ReconcileFinalizePending,
    ReconcileIntake,
    ReconcileLatencyTimeout,
    ReconcileResolvedGate,
    ReconcileStaleGate,
    SessionStatus,
    TicketCreateRequest,
    TicketTransitionRequest,
    TicketUpdateRequest,
)
from waypoint.storage import ManagerTicketConflict, Storage

_S = ManagerTicketState

# A lead session in one of these has settled without living work — reconcile flags
# its ticket as a resume candidate (a missing session counts the same).
_DEAD_SESSION_STATUSES: frozenset[SessionStatus] = frozenset(
    {SessionStatus.EXITED, SessionStatus.ERROR}
)

# Terminal states have no outgoing edges.
_TERMINAL_STATES: frozenset[ManagerTicketState] = frozenset(
    {_S.MERGED, _S.DEFERRED, _S.ABANDONED}
)
# The tech-lead runs in the manager's own working tree (no per-ticket sibling
# worktree), so the tree is a single serial resource: a ticket holds it from the
# moment it is delegated (its branch is checked out) until it reaches a terminal
# state, and no second ticket may occupy it in the meantime. Only the off-tree
# states (intake/triaged/ready and the read-only spec_pending/spec_review, where a
# PRD/RFC writer runs in parallel) leave the tree free.
_TREE_STATES: frozenset[ManagerTicketState] = frozenset(
    {
        _S.DELEGATED,
        _S.BUILDING,
        _S.REVISING,
        _S.BLOCKED,
        _S.REVIEW_REQUESTED,
    }
)
# There is exactly one shared tree, so at most one ticket may occupy it at a time.
# This is intrinsic to the single-tree model, not a tunable — more than one would
# mean two leads editing the same tree.
_TREE_CAPACITY = 1
# Genuinely awaiting a human decision: ``awaiting_since`` is stamped on entry and
# cleared on exit so a latency timeout only counts real human waits.
_AWAITING_STATES: frozenset[ManagerTicketState] = frozenset(
    {_S.SPEC_REVIEW, _S.BLOCKED, _S.REVIEW_REQUESTED}
)
# States whose self-loop is the lead-died / writer-died resume (a fresh session
# bound to the ticket branch preserved in the working tree), consuming the
# ``lead_restarts`` budget.
_RESUMABLE_STATES: frozenset[ManagerTicketState] = frozenset(
    {
        _S.SPEC_PENDING,
        _S.DELEGATED,
        _S.BUILDING,
        _S.REVISING,
        _S.BLOCKED,
        _S.REVIEW_REQUESTED,
    }
)

# In-flight work: the active build states, for the board rollup's "in flight".
_IN_FLIGHT_STATES: frozenset[ManagerTicketState] = frozenset(
    {_S.DELEGATED, _S.BUILDING, _S.REVISING}
)

# The lifecycle-lane taxonomy the board groups cards by. The keys and their
# state membership mirror ``packages/web-core/src/board.ts`` (LANES); the
# backend owns this copy so the query summary can report lane counts without
# importing the frontend. The dict order is the canonical lane order.
_LANES: dict[str, tuple[ManagerTicketState, ...]] = {
    "intake": (_S.INTAKE, _S.TRIAGED),
    "spec": (_S.SPEC_PENDING, _S.SPEC_REVIEW),
    "ready": (_S.READY,),
    "build": (_S.DELEGATED, _S.BUILDING, _S.REVISING),
    "blocked": (_S.BLOCKED,),
    "review": (_S.REVIEW_REQUESTED,),
    "done": (_S.MERGED, _S.DEFERRED, _S.ABANDONED),
}


def _summarize_states(state_counts: dict[str, int]) -> ManagerTicketSummary:
    """Fold per-state counts into the board's lane and rollup aggregates."""
    lanes = {
        lane: sum(state_counts.get(str(state), 0) for state in states)
        for lane, states in _LANES.items()
    }
    return ManagerTicketSummary(
        total=sum(state_counts.values()),
        lanes=lanes,
        awaiting_count=sum(
            state_counts.get(str(state), 0) for state in _AWAITING_STATES
        ),
        in_flight_count=sum(
            state_counts.get(str(state), 0) for state in _IN_FLIGHT_STATES
        ),
        blocked_count=state_counts.get(str(_S.BLOCKED), 0),
        merged_count=state_counts.get(str(_S.MERGED), 0),
    )


# ─── Ticket-page cursor ───

_CURSOR_VERSION = 1


class ManagerCursorError(Exception):
    """A malformed, tampered, or query-mismatched continuation cursor (→ 422)."""


def _priority_rank(priority: str, priority_order: Sequence[str]) -> int:
    # Mirror ``Storage._priority_case``: configured order first, unknown after.
    try:
        return list(priority_order).index(priority)
    except ValueError:
        return len(priority_order)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _cursor_signature(payload: bytes, secret: str) -> bytes:
    return hmac.new(secret.encode(), payload, hashlib.sha256).digest()


def encode_ticket_cursor(
    query: ManagerTicketListQuery, boundary: list[Any], secret: str
) -> str:
    """A signed, query-bound continuation token for the row at ``boundary``."""
    body = {"v": _CURSOR_VERSION, "fp": query.fingerprint(), "k": boundary}
    payload = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
    signature = _cursor_signature(payload, secret)
    return f"{_b64url_encode(payload)}.{_b64url_encode(signature)}"


def decode_ticket_cursor(
    cursor: str, query: ManagerTicketListQuery, secret: str
) -> tuple[Any, ...]:
    """Validate ``cursor`` against ``query`` and return its keyset boundary.

    Raises ``ManagerCursorError`` for any malformed, tampered, version-stale, or
    query-mismatched token — the boundary is never guessed.
    """
    try:
        payload_b64, signature_b64 = cursor.split(".", 1)
        payload = _b64url_decode(payload_b64)
        signature = _b64url_decode(signature_b64)
    except (ValueError, TypeError):
        raise ManagerCursorError("malformed cursor") from None
    if not hmac.compare_digest(signature, _cursor_signature(payload, secret)):
        raise ManagerCursorError("bad cursor signature")
    try:
        body = json.loads(payload)
    except json.JSONDecodeError:
        raise ManagerCursorError("malformed cursor") from None
    if not isinstance(body, dict) or body.get("v") != _CURSOR_VERSION:
        raise ManagerCursorError("unsupported cursor version")
    if body.get("fp") != query.fingerprint():
        raise ManagerCursorError("cursor does not match query")
    keyset = body.get("k")
    if not isinstance(keyset, list) or not keyset:
        raise ManagerCursorError("malformed cursor")
    return tuple(keyset)


# The transition table as data: legal ``to`` states for each ``from`` state.
# Self-loops on the six resumable states are the lead/writer-died resume edge.
_ADJACENCY: dict[ManagerTicketState, frozenset[ManagerTicketState]] = {
    _S.INTAKE: frozenset({_S.TRIAGED}),
    _S.TRIAGED: frozenset({_S.SPEC_PENDING, _S.READY, _S.ABANDONED}),
    _S.SPEC_PENDING: frozenset({_S.SPEC_REVIEW, _S.SPEC_PENDING, _S.BLOCKED}),
    _S.SPEC_REVIEW: frozenset({_S.READY, _S.SPEC_PENDING, _S.ABANDONED}),
    _S.READY: frozenset({_S.DELEGATED}),
    _S.DELEGATED: frozenset({_S.BUILDING, _S.READY, _S.BLOCKED, _S.DELEGATED}),
    _S.BUILDING: frozenset({_S.REVIEW_REQUESTED, _S.BLOCKED, _S.BUILDING}),
    _S.BLOCKED: frozenset(
        {_S.BUILDING, _S.READY, _S.SPEC_PENDING, _S.ABANDONED, _S.BLOCKED}
    ),
    _S.REVIEW_REQUESTED: frozenset(
        {
            _S.REVISING,
            _S.MERGED,
            _S.DEFERRED,
            _S.ABANDONED,
            _S.BLOCKED,
            _S.REVIEW_REQUESTED,
        }
    ),
    _S.REVISING: frozenset({_S.REVIEW_REQUESTED, _S.BLOCKED, _S.REVISING}),
    _S.MERGED: frozenset(),
    _S.DEFERRED: frozenset(),
    _S.ABANDONED: frozenset(),
}


class ManagerStateError(Exception):
    """A rejected transition / invariant / policy check (mapped to 409)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def legal_targets(state: ManagerTicketState) -> list[ManagerTicketState]:
    return sorted(_ADJACENCY[state], key=lambda s: s.value)


def _holds_tree(ticket: ManagerTicket) -> bool:
    """Whether a ticket occupies the shared working tree.

    A tree-state ticket holds the tree, except a ``blocked`` one with no branch: a
    writer that deems a ``spec_pending`` ticket infeasible escalates it
    ``spec_pending → blocked`` without ever cutting a branch, and a budget-exhausted
    delegate clears the dropped branch on ``delegated → blocked``, so that ticket
    occupies no tree and must not block a build from being delegated.
    """
    return ticket.state in _TREE_STATES and not (
        ticket.state == _S.BLOCKED and not ticket.branch
    )


def tree_state(tickets: Iterable[ManagerTicket]) -> ManagerTreeState:
    held = next((t.id for t in tickets if _holds_tree(t)), None)
    return ManagerTreeState(free=held is None, held_by=held)


def apply_transition(
    ticket: ManagerTicket,
    request: TicketTransitionRequest,
    config: ManagerConfig,
    now: datetime,
) -> ManagerTicket:
    """Return the ticket advanced by ``request`` (pure; no persistence).

    Validates edge legality and the per-edge budget guards, applies the counter
    increments and provided meta, and maintains ``awaiting_since``. Raises
    :class:`ManagerStateError` for an illegal edge or an exhausted budget. Global
    scheduler invariants (slot cap, ≤1 spec_pending, unique lead title) are
    enforced separately by :func:`check_invariants` over the whole set.
    """
    frm = ticket.state
    to = request.to
    if frm in _TERMINAL_STATES:
        raise ManagerStateError(
            f"ticket {ticket.id} is terminal ({frm.value}); no transitions"
        )
    if to not in _ADJACENCY[frm]:
        raise ManagerStateError(f"illegal transition {frm.value} -> {to.value}")

    updates: dict[str, object] = {"state": to, "updated_at": now}
    is_self = to == frm

    if is_self:
        # Lead/writer-died resume: consume the restart budget, not the spawn one.
        if ticket.lead_restarts >= config.max_lead_restarts:
            raise ManagerStateError(
                f"lead-restart budget exhausted ({ticket.lead_restarts} >= "
                f"{config.max_lead_restarts}); escalate to blocked"
            )
        updates["lead_restarts"] = ticket.lead_restarts + 1
    elif frm == _S.READY and to == _S.DELEGATED:
        # Initial delegate: consume the spawn budget, not the restart one.
        if ticket.attempts >= config.max_delegate_attempts:
            raise ManagerStateError(
                f"delegate budget exhausted ({ticket.attempts} >= "
                f"{config.max_delegate_attempts}); escalate to blocked"
            )
        updates["attempts"] = ticket.attempts + 1
    elif frm == _S.DELEGATED and to == _S.READY:
        # Retry after a spawn failure — only while budget for another delegate
        # remains; otherwise the only legal move out of delegated is -> blocked.
        if ticket.attempts >= config.max_delegate_attempts:
            raise ManagerStateError(
                f"delegate budget exhausted ({ticket.attempts} >= "
                f"{config.max_delegate_attempts}); escalate to blocked"
            )

    if request.scale is not None:
        updates["scale"] = request.scale
    if request.kind is not None:
        updates["kind"] = request.kind
    if request.spec_ref is not None:
        updates["spec_ref"] = request.spec_ref
    if request.intended_lead_title is not None:
        updates["intended_lead_title"] = request.intended_lead_title
    if request.lead_session_id is not None:
        updates["lead_session_id"] = request.lead_session_id
    if request.branch is not None:
        updates["branch"] = request.branch
    if request.pr_url is not None:
        updates["pr_url"] = request.pr_url
    if request.is_partial is not None:
        updates["is_partial"] = request.is_partial
    if request.footprint is not None:
        updates["footprint"] = list(request.footprint)
    if request.deps is not None:
        updates["deps"] = list(request.deps)

    if to in _AWAITING_STATES and not is_self:
        updates["awaiting_since"] = now
    elif to not in _AWAITING_STATES:
        updates["awaiting_since"] = None

    # A non-self transition ends the current gate episode: clear the recorded gate
    # item so the next gate's post records a fresh one and the answer read never
    # resolves this ticket's earlier gate. A self-loop (lead-died resume) keeps it —
    # the gate item is still the live, unanswered one.
    if not is_self:
        updates["inbox_item_id"] = None

    return ticket.model_copy(update=updates)


def check_invariants(tickets: Sequence[ManagerTicket], config: ManagerConfig) -> None:
    """Enforce the server-side scheduler invariants over the whole ticket set."""
    on_tree = sum(1 for t in tickets if _holds_tree(t))
    if on_tree > _TREE_CAPACITY:
        raise ManagerStateError(
            f"working-tree cap exceeded: {on_tree} tickets occupy the shared "
            f"tree (delegated..review_requested) > {_TREE_CAPACITY}"
        )
    if sum(1 for t in tickets if t.state == _S.SPEC_PENDING) > 1:
        raise ManagerStateError(
            "at most one ticket may be in 'spec_pending' (serial analysis)"
        )
    titles = [
        t.intended_lead_title
        for t in tickets
        if t.state not in _TERMINAL_STATES and t.intended_lead_title
    ]
    duplicates = sorted({title for title in titles if titles.count(title) > 1})
    if duplicates:
        raise ManagerStateError(
            "intended_lead_title must be unique across live tickets: " f"{duplicates}"
        )
    for ticket in tickets:
        if ticket.attempts > config.max_delegate_attempts:
            raise ManagerStateError(
                f"ticket {ticket.id}: attempts {ticket.attempts} exceeds "
                f"max_delegate_attempts {config.max_delegate_attempts}"
            )
        if ticket.lead_restarts > config.max_lead_restarts:
            raise ManagerStateError(
                f"ticket {ticket.id}: lead_restarts {ticket.lead_restarts} exceeds "
                f"max_lead_restarts {config.max_lead_restarts}"
            )


def _priority_index(priority: str, config: ManagerConfig) -> int:
    # p0..p3 with p0 highest; an unknown priority sorts last.
    try:
        return config.priority_levels.index(priority)
    except ValueError:
        return len(config.priority_levels)


def _recommended_action(
    ticket: ManagerTicket,
    config: ManagerConfig,
    tree: ManagerTreeState,
    spec_busy: bool,
) -> tuple[ManagerTicketState, str, str] | None:
    """The single autonomous forward move the manager should drive for a ticket.

    Only the manager-initiated *pull* transitions are recommended (triage, spec,
    trivial-ready, delegate); the human/lead-driven edges (approve, merge,
    lead-accepted, done, …) are enacted when the manager observes the external
    signal and are surfaced as legal transitions, not recommendations.
    """
    if ticket.state == _S.INTAKE:
        return (_S.TRIAGED, "triage", "new ticket awaiting triage")
    if ticket.state == _S.TRIAGED:
        if ticket.scale == ManagerTicketScale.SUBSTANTIAL:
            if spec_busy:
                return None
            return (_S.SPEC_PENDING, "substantial", "substantial ticket needs a spec")
        if ticket.scale == ManagerTicketScale.TRIVIAL:
            return (_S.READY, "trivial", "trivial ticket is ready to delegate")
        return None
    if ticket.state == _S.READY:
        if not tree.free:
            return None
        if ticket.attempts >= config.max_delegate_attempts:
            return None
        return (_S.DELEGATED, "delegate", "working tree free; delegate to a lead")
    return None


def compute_next(
    tickets: Sequence[ManagerTicket],
    config: ManagerConfig,
    tried: Iterable[str] = (),
) -> ManagerNextResponse:
    """Re-anchor: derived tree state, per-ticket legal transitions, and the single
    highest-priority recommended action (priority then FIFO, tree/invariant
    gated), excluding any ticket in this drain's ``tried`` set."""
    tried_set = set(tried)
    tree = tree_state(tickets)
    live = [t for t in tickets if t.state not in _TERMINAL_STATES]
    per_ticket = [
        ManagerTicketTransitions(
            ticket_id=t.id,
            priority=t.priority,
            state=t.state,
            legal_transitions=legal_targets(t.state),
        )
        for t in live
    ]
    spec_busy = any(t.state == _S.SPEC_PENDING for t in tickets)
    ordered = sorted(
        live, key=lambda t: (_priority_index(t.priority, config), t.created_at, t.id)
    )
    recommended: ManagerRecommendedAction | None = None
    for ticket in ordered:
        if ticket.id in tried_set:
            continue
        action = _recommended_action(ticket, config, tree, spec_busy)
        if action is not None:
            to_state, event, reason = action
            recommended = ManagerRecommendedAction(
                ticket_id=ticket.id,
                from_state=ticket.state,
                to_state=to_state,
                event=event,
                reason=reason,
            )
            break
    return ManagerNextResponse(tree=tree, tickets=per_ticket, recommended=recommended)


class ManagerManager:
    """CRUD orchestration for one manager's state machine (scoped by id)."""

    def __init__(self, storage: Storage, manager_id: str) -> None:
        self._storage = storage
        self._manager_id = manager_id

    @property
    def manager_id(self) -> str:
        return self._manager_id

    @staticmethod
    def _new_id() -> str:
        return f"ticket-{secrets.token_hex(4)}"

    def config(self) -> ManagerConfig:
        return self._storage.get_manager_config(self._manager_id) or ManagerConfig(
            id=self._manager_id
        )

    def list_tickets(self) -> list[ManagerTicket]:
        return self._storage.list_manager_tickets(manager_id=self._manager_id)

    def list_tickets_page(
        self,
        query: ManagerTicketListQuery,
        *,
        limit: int,
        cursor: str | None,
        cursor_secret: str,
    ) -> ManagerTicketPage:
        """One board page for ``query`` plus its full-result summary.

        Priority filter/sort resolve against this manager's configured
        ``priority_levels``. An out-of-config requested priority raises 422
        (a typo must not read as an empty board); the cursor is validated and
        bound to the exact normalized query.
        """
        query = query.normalized()
        config = self.config()
        priority_order = config.priority_levels
        unknown = [p for p in query.priority if p not in priority_order]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"unknown priority {unknown!r}; "
                    f"expected one of {priority_order}"
                ),
            )
        keyset: tuple[Any, ...] | None = None
        if cursor:
            try:
                keyset = decode_ticket_cursor(cursor, query, cursor_secret)
            except ManagerCursorError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=str(exc),
                ) from exc
        rows, state_counts = self._storage.query_manager_tickets(
            manager_id=self._manager_id,
            q=query.q,
            states=query.state,
            priorities=query.priority,
            scales=query.scale,
            sort=query.sort,
            direction=query.direction,
            priority_order=priority_order,
            limit=limit,
            keyset=keyset,
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor: str | None = None
        if has_more and page:
            boundary = self._ticket_boundary(page[-1], query.sort, priority_order)
            next_cursor = encode_ticket_cursor(query, boundary, cursor_secret)
        return ManagerTicketPage(
            tickets=page,
            next_cursor=next_cursor,
            summary=_summarize_states(state_counts),
        )

    @staticmethod
    def _ticket_boundary(
        ticket: ManagerTicket,
        sort: ManagerTicketSort,
        priority_order: Sequence[str],
    ) -> list[Any]:
        # The keyset values for ``ticket`` under ``sort``; the timestamp forms use
        # ``isoformat`` so the boundary is byte-identical to the stored column.
        if sort == ManagerTicketSort.ID:
            return [ticket.id]
        if sort == ManagerTicketSort.PRIORITY:
            # (unknown-group flag, rank, id) — the three ordering columns.
            unknown = 0 if ticket.priority in priority_order else 1
            return [
                unknown,
                _priority_rank(ticket.priority, priority_order),
                ticket.id,
            ]
        if sort == ManagerTicketSort.CREATED_AT:
            return [ticket.created_at.isoformat(), ticket.id]
        return [ticket.updated_at.isoformat(), ticket.id]

    def get_ticket(self, ticket_id: str) -> ManagerTicket:
        ticket = self._storage.get_manager_ticket(
            ticket_id, manager_id=self._manager_id
        )
        if ticket is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown ticket: {ticket_id!r}",
            )
        return ticket

    def create_ticket(self, request: TicketCreateRequest) -> ManagerTicket:
        config = self.config()
        if request.priority not in config.priority_levels:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"unknown priority {request.priority!r}; "
                    f"expected one of {config.priority_levels}"
                ),
            )
        now = datetime.now(UTC)
        ticket = ManagerTicket(
            id=request.id or self._new_id(),
            manager_id=self._manager_id,
            title=request.title,
            priority=request.priority,
            kind=request.kind,
            scale=request.scale,
            state=ManagerTicketState.INTAKE,
            footprint=list(request.footprint),
            deps=list(request.deps),
            created_at=now,
            updated_at=now,
        )
        try:
            return self._storage.create_manager_ticket(ticket)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"a ticket with id {ticket.id!r} already exists",
            ) from exc

    def update_ticket(
        self, ticket_id: str, request: TicketUpdateRequest
    ) -> ManagerTicket:
        ticket = self.get_ticket(ticket_id)
        config = self.config()
        updates: dict[str, object] = {"updated_at": datetime.now(UTC)}
        if request.priority is not None:
            if request.priority not in config.priority_levels:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"unknown priority {request.priority!r}; "
                        f"expected one of {config.priority_levels}"
                    ),
                )
            updates["priority"] = request.priority
        if request.kind is not None:
            updates["kind"] = request.kind
        if request.scale is not None:
            updates["scale"] = request.scale
        if request.footprint is not None:
            updates["footprint"] = list(request.footprint)
        if request.deps is not None:
            updates["deps"] = list(request.deps)
        if request.spec_ref is not None:
            updates["spec_ref"] = request.spec_ref
        if request.intended_lead_title is not None:
            updates["intended_lead_title"] = request.intended_lead_title
        if request.lead_session_id is not None:
            updates["lead_session_id"] = request.lead_session_id
        if request.branch is not None:
            updates["branch"] = request.branch
        if request.pr_url is not None:
            updates["pr_url"] = request.pr_url
        if request.inbox_item_id is not None:
            updates["inbox_item_id"] = request.inbox_item_id
        if request.is_partial is not None:
            updates["is_partial"] = request.is_partial
        if request.reset_attempts:
            updates["attempts"] = 0
        if request.reset_lead_restarts:
            updates["lead_restarts"] = 0
        updated = ticket.model_copy(update=updates)
        others = [
            t
            for t in self._storage.list_manager_tickets(manager_id=self._manager_id)
            if t.id != ticket_id
        ]
        try:
            check_invariants([*others, updated], config)
        except ManagerStateError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=exc.detail
            ) from exc
        try:
            return self._storage.update_manager_ticket(updated)
        except ManagerTicketConflict as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"ticket {ticket_id!r} was modified concurrently; retry",
            ) from exc

    def transition(
        self, ticket_id: str, request: TicketTransitionRequest
    ) -> ManagerTicket:
        ticket = self.get_ticket(ticket_id)
        config = self.config()
        now = datetime.now(UTC)
        try:
            advanced = apply_transition(ticket, request, config, now)
            others = [
                t
                for t in self._storage.list_manager_tickets(manager_id=self._manager_id)
                if t.id != ticket_id
            ]
            check_invariants([*others, advanced], config)
        except ManagerStateError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=exc.detail
            ) from exc
        try:
            return self._storage.update_manager_ticket(advanced)
        except ManagerTicketConflict as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"ticket {ticket_id!r} was modified concurrently; retry",
            ) from exc

    def delete_ticket(self, ticket_id: str) -> None:
        if not self._storage.delete_manager_ticket(
            ticket_id, manager_id=self._manager_id
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown ticket: {ticket_id!r}",
            )

    def deinit(self) -> int:
        """Tear this manager down: drop its tickets and its persisted config.
        Returns the ticket count removed. Clears state records only — spawned
        sessions, branches, and board channels are reaped separately."""
        removed = self._storage.clear_manager_tickets(self._manager_id)
        self._storage.clear_manager_config(self._manager_id)
        return removed

    def next(self, tried: Iterable[str] = ()) -> ManagerNextResponse:
        return compute_next(
            self._storage.list_manager_tickets(manager_id=self._manager_id),
            self.config(),
            tried,
        )

    def state(self) -> ManagerStateResponse:
        config = self._storage.get_manager_config(self._manager_id)
        tickets = self._storage.list_manager_tickets(manager_id=self._manager_id)
        return ManagerStateResponse(
            config=config, tree=tree_state(tickets), tickets=tickets
        )

    def reconcile(self, now: datetime) -> ManagerReconcileReport:
        """Aggregate the drain's server-derivable reconcile signals in one snapshot.

        Read-only: it reports what the manager should adopt (unregistered intake,
        dead leads, latency timeouts, stale gates); the manager still decides and
        acts. External signals (a PR's CI/merge state) stay in the agent's shell.
        """
        config = self.config()
        tickets = self._storage.list_manager_tickets(manager_id=self._manager_id)
        rc = config.render_context
        owner = config.owner_session_id

        intake: list[ReconcileIntake] = []
        if rc is not None and rc.tickets_channel:
            known = {t.id for t in tickets}
            for entry in self._storage.list_board_entries(rc.tickets_channel):
                # Keyless posts are the human's requests; the manager's own registry
                # writes are keyed cells (`ticket:<id>`). A post whose board-entry id
                # is not yet a ticket, by an author other than the manager, is intake.
                if entry.key is not None:
                    continue
                if owner is not None and entry.author_session_id == owner:
                    continue
                if str(entry.id) in known:
                    continue
                raw_priority = entry.metadata.get("priority")
                priority = (
                    raw_priority
                    if isinstance(raw_priority, str)
                    and raw_priority in config.priority_levels
                    else None
                )
                intake.append(
                    ReconcileIntake(
                        id=entry.id,
                        author_session_id=entry.author_session_id,
                        text=entry.text,
                        priority=priority,
                    )
                )

        # Only the tickets' leads: loading every session takes much longer.
        sessions = {
            lead_id: self._storage.get_session(lead_id)
            for ticket in tickets
            if (lead_id := ticket.lead_session_id) is not None
        }
        dead_leads: list[ReconcileDeadLead] = []
        for ticket in tickets:
            if ticket.state not in _RESUMABLE_STATES:
                continue
            # A branch-less blocked ticket is an infeasible spec or a budget-exhausted
            # delegate awaiting a human decision, not a build to resume onto a branch.
            if ticket.state == _S.BLOCKED and not ticket.branch:
                continue
            # A blocked ticket whose lead-restart budget is spent waits on the human's
            # retry/abandon gate; the retry resets the budget and revives it.
            if (
                ticket.state == _S.BLOCKED
                and ticket.lead_restarts >= config.max_lead_restarts
            ):
                continue
            session = (
                sessions.get(ticket.lead_session_id)
                if ticket.lead_session_id is not None
                else None
            )
            if session is not None and session.status not in _DEAD_SESSION_STATUSES:
                continue
            dead_leads.append(
                ReconcileDeadLead(
                    ticket_id=ticket.id,
                    state=ticket.state,
                    lead_session_id=ticket.lead_session_id,
                    lead_status=session.status.value if session is not None else None,
                )
            )

        latency_timeouts: list[ReconcileLatencyTimeout] = []
        for ticket in tickets:
            if ticket.state not in _AWAITING_STATES:
                continue
            item = (
                self._storage.get_inbox_item(ticket.inbox_item_id)
                if ticket.inbox_item_id is not None
                else None
            )
            # A resolved gate means the human has answered; the wait now falls to the
            # manager's transition or an external merge, and a latency timeout does not
            # apply.
            if item is not None and item.status == InboxStatus.RESOLVED:
                continue
            # Measure from when a live gate item last existed, so a re-opened gate
            # (or one the human deleted) earns a fresh wait rather than abandoning
            # against a stale entry time.
            waiting_since = (
                item.created_at if item is not None else ticket.awaiting_since
            )
            if waiting_since is None:
                continue
            elapsed = (now - waiting_since).total_seconds() / 3600
            # Floor the threshold at 1 hour: a 0-hour config would make every gate an
            # instant timeout, matching the skill's self-wake floor.
            if elapsed >= max(config.human_latency_hours, 1):
                latency_timeouts.append(
                    ReconcileLatencyTimeout(
                        ticket_id=ticket.id,
                        state=ticket.state,
                        waiting_since=waiting_since,
                        hours_elapsed=elapsed,
                    )
                )

        stale_gates: list[ReconcileStaleGate] = []
        for ticket in tickets:
            if ticket.state not in _AWAITING_STATES:
                continue
            if (
                ticket.inbox_item_id is not None
                and self._storage.get_inbox_item(ticket.inbox_item_id) is not None
            ):
                continue
            stale_gates.append(
                ReconcileStaleGate(
                    ticket_id=ticket.id,
                    state=ticket.state,
                    awaiting_since=ticket.awaiting_since,
                )
            )

        finalize_pending: list[ReconcileFinalizePending] = []
        for ticket in tickets:
            # A terminal ticket that still carries its branch reached the tree and was
            # not finalized — a crash between recording the terminal and the reap.
            if ticket.state in _TERMINAL_STATES and ticket.branch:
                finalize_pending.append(
                    ReconcileFinalizePending(
                        ticket_id=ticket.id,
                        state=ticket.state,
                        branch=ticket.branch,
                        lead_session_id=ticket.lead_session_id,
                    )
                )

        resolved_gates: list[ReconcileResolvedGate] = []
        for ticket in tickets:
            # An awaiting ticket whose gate the human answered but whose transition
            # has not happened — a re-spec deferred by the busy spec_pending slot, or
            # a crash between the answer and the transition. Re-driving the gate
            # handler re-fires it; a normal answer transitions out the same drain and
            # so never lingers here.
            if ticket.state not in _AWAITING_STATES or ticket.inbox_item_id is None:
                continue
            item = self._storage.get_inbox_item(ticket.inbox_item_id)
            if item is not None and item.status == InboxStatus.RESOLVED:
                resolved_gates.append(
                    ReconcileResolvedGate(
                        ticket_id=ticket.id,
                        state=ticket.state,
                        inbox_item_id=ticket.inbox_item_id,
                    )
                )

        return ManagerReconcileReport(
            unregistered_intake=intake,
            dead_leads=dead_leads,
            latency_timeouts=latency_timeouts,
            stale_gates=stale_gates,
            finalize_pending=finalize_pending,
            resolved_gates=resolved_gates,
        )


class ManagerRegistry:
    """Instance-wide registry of managers (one per repository).

    Resolves a scoped :class:`ManagerManager` by id, enumerates managers for the
    board switcher, and owns the operations that span the set: mint/resolve at
    ``init`` (keyed by ``repo_dir``), channel-collision enforcement, and the
    owner-session-delete cascade.
    """

    def __init__(self, storage: Storage) -> None:
        self._storage = storage

    @staticmethod
    def _new_id() -> str:
        return f"mgr-{secrets.token_hex(4)}"

    def get(self, manager_id: str) -> ManagerManager:
        return ManagerManager(self._storage, manager_id)

    def exists(self, manager_id: str) -> bool:
        return self._storage.get_manager_config(manager_id) is not None

    def require(self, manager_id: str) -> ManagerManager:
        if not self.exists(manager_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown manager: {manager_id!r}",
            )
        return self.get(manager_id)

    def resolve_by_repo(self, repo_dir: str) -> ManagerManager | None:
        config = self._storage.get_manager_config_by_repo(repo_dir)
        return self.get(config.id) if config is not None else None

    def list_summaries(self) -> list[ManagerSummary]:
        summaries: list[ManagerSummary] = []
        for config in self._storage.list_manager_configs():
            tickets = self._storage.list_manager_tickets(manager_id=config.id)
            attention = sum(1 for t in tickets if t.state in _AWAITING_STATES)
            summaries.append(
                ManagerSummary(
                    id=config.id,
                    project=config.project,
                    repo_dir=config.repo_dir,
                    owner_session_id=config.owner_session_id,
                    ticket_count=len(tickets),
                    attention_count=attention,
                )
            )
        return summaries

    def init(self, request: ManagerInitRequest) -> ManagerConfig:
        """Mint or resolve a manager for ``config.repo_dir`` and persist its config.

        A repo with no manager yet gets a freshly minted id; a re-init from the
        same repo reuses the existing id and tickets (idempotent). ``init``
        replaces the config wholesale from the manifest, which never carries an
        owner; a previously-recorded ``owner_session_id`` is preserved when this
        call does not supply one, so re-running init after a manifest edit does not
        drop the session-delete cascade binding. Board channels must not collide
        with another manager's.
        """
        config = request.config
        existing = (
            self._storage.get_manager_config_by_repo(config.repo_dir)
            if config.repo_dir
            else None
        )
        # No repo match: adopt a migrated legacy manager that carries no repo binding
        # yet (its templates_dir was customized off the default layout, so migration
        # could not recover its repo). A legacy DB migrates to exactly one manager, so
        # a lone unbound manager is unambiguous; more than one means a genuine new repo.
        if existing is None and config.repo_dir:
            unbound = [
                c for c in self._storage.list_manager_configs() if not c.repo_dir
            ]
            if len(unbound) == 1:
                existing = unbound[0]
        if existing is not None:
            owner = config.owner_session_id or existing.owner_session_id
            config = config.model_copy(
                update={"id": existing.id, "owner_session_id": owner}
            )
        else:
            config = config.model_copy(update={"id": config.id or self._new_id()})
        self._check_channel_collision(config)
        return self._storage.set_manager_config(config)

    def deinit_owned_by(self, session_id: str) -> int:
        """Cascade a deinit for every manager owned by a deleted session, so a
        deleted manager never leaves orphaned backlog state behind."""
        count = 0
        for config in self._storage.get_manager_config_by_owner(session_id):
            self.get(config.id).deinit()
            count += 1
        return count

    def _check_channel_collision(self, config: ManagerConfig) -> None:
        rc = config.render_context
        if rc is None:
            return
        channels = {c for c in (rc.tickets_channel, rc.ticket_channel_prefix) if c}
        if not channels:
            return
        for other in self._storage.list_manager_configs():
            if other.id == config.id or other.render_context is None:
                continue
            other_rc = other.render_context
            other_channels = {
                c
                for c in (other_rc.tickets_channel, other_rc.ticket_channel_prefix)
                if c
            }
            clash = sorted(channels & other_channels)
            if clash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"board channel(s) {clash} already used by manager "
                        f"{other.id!r} (project {other.project!r}); choose distinct "
                        "channels for this project"
                    ),
                )
