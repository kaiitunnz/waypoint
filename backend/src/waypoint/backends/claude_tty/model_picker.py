"""Set a running Claude's model through its ``/model`` selector, for the session
only.

A pick there changes the model without restarting the process, so background
tasks keep running, and a pick made with ``s`` writes no setting. Every key is
sent after reading the screen it lands on.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, ValidationError

from waypoint.backends.claude_code.models import (
    claude_alias_targets,
    claude_model_family,
    claude_models_for_version,
    link_equivalent_ids,
)
from waypoint.backends.claude_code.pane_input import DELETE_ROW
from waypoint.backends.claude_tty import pane_dialog
from waypoint.backends.pane_text import strip_whitespace
from waypoint.backends.tmux.adapter import TmuxAdapter
from waypoint.schemas import find_model_option

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

# The session's ``transport_state`` key of its ``PickMarker``.
STATE_KEY = "model_pick"

# The wait between reads of the pane.
POLL_SECONDS = 0.25
# Polls for a screen a key should bring up.
_PASSES = 24
# Rows the cursor may cross.
_MAX_STEPS = 30
# Rounds of closing what a pick left open.
_CLOSE_ROUNDS = 16
# Reads in a row with nothing to close that end it: a selector may draw late.
_CLEAN_READS = 4
# Reads of a screen unchanged by an Esc before it is sent again.
_ESC_READS = 4
# The trailing space closes the command menu, so Enter runs the command typed.
_COMMAND = b"/model "
_UP, _DOWN, _ESC, _ENTER = b"\x1b[A", b"\x1b[B", b"\x1b", b"\r"


class PickMarker(BaseModel):
    """A pick of Waypoint's, held in ``transport_state`` from before its first
    key until the transcript accounts for it."""

    # The names Claude may report for the model, case-folded; empty until the
    # key that picks is sent.
    names: list[str] = Field(default_factory=list)
    # Whether the key that picks was sent, so a report of the pick may follow.
    pressed: bool = False

    def reports(self, label: str) -> bool:
        """Whether a transcript's record of a pick of ``label`` is of this one."""
        return self.pressed and label.strip().casefold() in self.names


def read_marker(state: Mapping[str, Any]) -> PickMarker | None:
    try:
        return PickMarker.model_validate(state.get(STATE_KEY))
    except ValidationError:
        return None


async def store_marker(
    runtime: "SessionRuntime", session_id: str, marker: PickMarker | None
) -> None:
    """Record the session's pick under way; None clears it."""
    session = runtime.storage.get_session(session_id)
    if session is None or (marker is None and STATE_KEY not in session.transport_state):
        return
    state = {k: v for k, v in session.transport_state.items() if k != STATE_KEY}
    if marker is not None:
        state[STATE_KEY] = marker.model_dump()
    await runtime.update_session_fields(session_id, transport_state=state)


@dataclass(frozen=True)
class ModelTarget:
    """What names the model to pick in the selector."""

    # The id to run, as chosen.
    model: str
    # Claude's own name for it; None for an id Claude does not name.
    label: str | None
    # Name columns, case-folded, whose row runs the model whatever it describes.
    names: frozenset[str]
    # The family's name, case-folded, whose row runs the model where it
    # describes ``label``.
    family: str | None


def model_target(model: str, cli_version: tuple[int, ...] | None) -> ModelTarget:
    """The selector's names for ``model`` on a CLI at ``cli_version``, taken from
    Claude's own catalogue: the selector never shows a configured label."""
    catalogue = link_equivalent_ids(
        claude_models_for_version(cli_version), claude_alias_targets(cli_version)
    )
    option = find_model_option(catalogue, model)
    family = claude_model_family(model)
    label = option.label if option else None
    names = {label.casefold()} if label else set()
    if option and family and model.removesuffix("[1m]") == family:
        # The family's own row runs the alias, and the 1M row runs it with [1m].
        if option.id == family:
            names.add(family)
        elif option.id == f"{family}[1m]":
            names.add(f"{family} (1m context)")
    return ModelTarget(model, label, frozenset(names), family)


def find_row(rows: list[pane_dialog.ModelRow], target: ModelTarget) -> int | None:
    """The row that runs ``target``, else None. The "Default" row is never it: it
    stands for whatever the default is."""
    indexed = [
        (index, row)
        for index, row in enumerate(rows)
        if not row.name.casefold().startswith("default")
    ]
    custom = strip_whitespace(f"Custom model ({target.model})").casefold()
    for index, row in indexed:
        if custom in strip_whitespace(row.description).casefold():
            return index
    for index, row in indexed:
        if row.name.casefold() in target.names:
            return index
    if target.label is None:
        return None
    for index, row in indexed:
        described = row.description.split("·")[0].strip()
        if (
            row.name.casefold() == target.family
            and described.casefold() == target.label.casefold()
        ):
            return index
    return None


def _pick_names(target: ModelTarget, row: pane_dialog.ModelRow) -> list[str]:
    """The names Claude may report for a pick of ``target`` on ``row``,
    case-folded."""
    names = [*target.names, row.name, row.description.split("·")[0].strip()]
    return sorted({name.casefold() for name in names if name})


async def _wait_for(
    adapter: TmuxAdapter, pane: str, accept: Callable[[str], bool]
) -> str | None:
    """The first screen ``accept`` takes, else None."""
    for _ in range(_PASSES):
        await asyncio.sleep(POLL_SECONDS)
        screen = await adapter.capture_snapshot(pane)
        if accept(screen):
            return screen
    return None


def _cursor(rows: list[pane_dialog.ModelRow]) -> int | None:
    return next((index for index, row in enumerate(rows) if row.selected), None)


def _cursor_left(screen: str, name: str) -> bool:
    """Whether the selector's cursor is off the row ``name``."""
    rows = pane_dialog.parse_model_rows(screen) or []
    index = _cursor(rows)
    return index is not None and rows[index].name != name


def _holds_command(screen: str) -> bool:
    typed = pane_dialog.composer_input(screen)
    return typed is not None and typed.rows == ("/model",)


def _is_closable(screen: str) -> bool:
    """Whether Esc on ``screen`` only closes what a pick opened."""
    # A selector a short pane cuts the title off reads as the effort popup.
    return pane_dialog.classify(screen) in (
        pane_dialog.PaneScreen.MODEL_SELECTOR,
        pane_dialog.PaneScreen.EFFORT_POPUP,
    ) or pane_dialog.shows_switch_confirm(screen)


async def pick_for_session(
    adapter: TmuxAdapter,
    pane: str,
    target: ModelTarget,
    *,
    still_idle: Callable[[], bool],
    on_press: Callable[[list[str]], Awaitable[None]],
) -> bool:
    """Open the selector from an empty input box, pick ``target`` for the session
    only, and confirm. ``on_press`` runs before the key that picks, with the
    names Claude may report for it. Returns whether Claude reported the pick; a
    False leaves whatever it opened for :func:`close`."""
    await adapter.send_bytes(pane, _COMMAND)
    if await _wait_for(adapter, pane, _holds_command) is None:
        return False
    if not still_idle():
        return False
    await adapter.send_bytes(pane, _ENTER)
    screen = await _wait_for(
        adapter,
        pane,
        lambda shown: pane_dialog.classify(shown)
        is pane_dialog.PaneScreen.MODEL_SELECTOR,
    )
    if screen is None or not pane_dialog.offers_session_only_pick(screen):
        return False

    row: pane_dialog.ModelRow | None = None
    for _ in range(_MAX_STEPS):
        rows = pane_dialog.parse_model_rows(screen) or []
        wanted, cursor = find_row(rows, target), _cursor(rows)
        if wanted is None or cursor is None:
            return False
        if wanted == cursor:
            row = rows[cursor]
            break
        await adapter.send_bytes(pane, _DOWN if wanted > cursor else _UP)
        moved = partial(_cursor_left, name=rows[cursor].name)
        if (next_screen := await _wait_for(adapter, pane, moved)) is None:
            return False
        screen = next_screen
    if row is None or not still_idle():
        return False

    names = _pick_names(target, row)
    await on_press(names)
    await adapter.send_bytes(pane, b"s")
    confirmed = False
    for _ in range(_PASSES):
        await asyncio.sleep(POLL_SECONDS)
        screen = await adapter.capture_snapshot(pane)
        if pane_dialog.shows_switch_confirm(screen):
            if not confirmed:
                if not pane_dialog.switch_confirm_highlights_yes(screen):
                    return False
                await adapter.send_bytes(pane, _ENTER)
                confirmed = True
        elif pane_dialog.shows_session_pick(screen, names):
            return True
    return False


async def close(adapter: TmuxAdapter, pane: str) -> bool:
    """Close the selector or confirmation a pick left open, and delete its command
    from the input box. Esc goes to those screens alone: on any other it would
    reject a dialog or interrupt a turn. Returns whether it closed one, which
    Claude records in the transcript."""
    closed = False
    clean = unchanged = 0
    escaped: str | None = None
    for _ in range(_CLOSE_ROUNDS):
        screen = await adapter.capture_snapshot(pane)
        if _is_closable(screen):
            clean = 0
            # A slow pane shows a closed screen a while longer, and a second Esc
            # would land on what follows it.
            unchanged = unchanged + 1 if screen == escaped else _ESC_READS
            if unchanged >= _ESC_READS:
                await adapter.send_bytes(pane, _ESC)
                escaped, unchanged, closed = screen, 0, True
        elif _holds_command(screen):
            clean = 0
            await adapter.send_bytes(pane, DELETE_ROW)
        elif (clean := clean + 1) >= _CLEAN_READS:
            break
        await asyncio.sleep(POLL_SECONDS)
    return closed
