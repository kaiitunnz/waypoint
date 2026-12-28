"""A model Claude switches to by itself is recorded beside the chosen one, on
both Claude transports."""

import asyncio
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import FedSource, jsonl, prompt
from test_held import _build, _client
from waypoint.backends.claude_code.adapter import (
    ClaudeCliAdapter,
    ClaudeSessionState,
)
from waypoint.backends.claude_code.model_fallback import (
    ModelSwitch,
    model_id_for_label,
    model_label,
    read_model_switch,
    record_model_switch,
    running_model,
)
from waypoint.backends.claude_code.plugin import ClaudeCodePlugin
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    BackendModelOption,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage

NOTE = "Claude switched from Opus 5.6 to Opus 5"
SWITCH = ModelSwitch("claude-opus-5-6", "claude-opus-5")


def make_session(
    settings: Settings, transport: str, model: str | None = "opus"
) -> SessionRecord:
    session_dir = settings.sessions_dir / "s1"
    session_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    return SessionRecord(
        id="s1",
        backend="claude_code",
        source=SessionSource.MANAGED,
        transport=transport,
        title="claude",
        cwd="/tmp",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        model=model,
        transport_state={"tmux_pane": "%0", "thread_id": "thread-1"},
        raw_log_path=str(session_dir / "raw.log"),
        structured_log_path=str(session_dir / "events.jsonl"),
    )


def make_runtime(
    tmp_path: Path, transport: str = "claude_tty", model: str | None = "opus"
) -> SessionRuntime:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    runtime = SessionRuntime(settings, Storage(settings.database_path))
    runtime.storage.create_session(make_session(settings, transport, model))
    return runtime


def session_of(runtime: SessionRuntime) -> SessionRecord:
    return runtime.get_session("s1")


def switch_notes(runtime: SessionRuntime) -> list[str]:
    return [
        event.text
        for event in runtime.storage.list_events("s1")
        if event.metadata.get("method") == "model.fallback"
    ]


@pytest.mark.parametrize(
    "record, switch",
    [
        (
            {
                "subtype": "model_refusal_fallback",
                "originalModel": "claude-opus-5-6",
                "fallbackModel": "claude-opus-5",
            },
            SWITCH,
        ),
        (
            {
                "subtype": "model_refusal_fallback",
                "original_model": "claude-opus-5-6",
                "fallback_model": "claude-opus-5",
            },
            SWITCH,
        ),
        ({"subtype": "model_refusal_fallback", "originalModel": "x"}, None),
        ({"subtype": "init", "model": "claude-opus-5"}, None),
    ],
    ids=["transcript", "stream-json", "partial", "other"],
)
def test_the_switch_record_is_read(
    record: dict[str, Any], switch: ModelSwitch | None
) -> None:
    assert read_model_switch(record) == switch


def test_a_note_uses_the_names_of_a_configured_catalogue() -> None:
    config = SimpleNamespace(
        model_fields_set={"models"},
        models=[BackendModelOption(id="claude-opus-5", label="House Opus")],
        extra_models=[],
    )
    runtime = MagicMock()
    runtime.settings.plugin_config.return_value = config

    assert model_label(runtime, "claude_code", "claude-opus-5") == "House Opus"
    assert model_id_for_label(runtime, "claude_code", "House Opus") == "claude-opus-5"
    # Claude's own name for a model, as a terminal pick reports it.
    assert model_id_for_label(runtime, "claude_code", "Sonnet 5.6") == "sonnet"


async def test_a_switch_recorded_while_a_model_is_applied_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)

    async def applying(*_: Any) -> None:
        await record_model_switch(runtime, "s1", SWITCH)

    monkeypatch.setattr(ClaudeTtyPlugin, "apply_model", applying)

    await runtime.set_model("s1", "opus")

    assert session_of(runtime).fallback_model is None


@pytest.mark.parametrize(
    "model, fallback, running",
    [
        ("opus[1m]", None, "opus[1m]"),
        ("opus[1m]", "claude-opus-5", "claude-opus-5[1m]"),
        ("opus", "claude-opus-5", "claude-opus-5"),
        (None, "claude-opus-5", "claude-opus-5"),
    ],
)
def test_the_window_is_read_for_the_running_model(
    model: str | None, fallback: str | None, running: str | None
) -> None:
    assert running_model(model, fallback) == running


async def test_a_switch_keeps_the_choice_and_notes_it_once(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)

    await record_model_switch(runtime, "s1", SWITCH)

    session = session_of(runtime)
    assert session.model == "opus"
    assert session.fallback_model == session.resolved_model == "claude-opus-5"
    assert switch_notes(runtime) == [NOTE]
    [note] = [e for e in runtime.storage.list_events("s1") if e.text == NOTE]
    # The default transcript view shows it.
    assert note.metadata["visibility"] == "important"
    # What a restarted backend reads.
    reopened = Storage(runtime.settings.database_path).get_session("s1")
    assert reopened is not None
    assert reopened.fallback_model == "claude-opus-5"


async def test_a_switch_on_a_session_with_no_chosen_model_records_the_original(
    tmp_path: Path,
) -> None:
    runtime = make_runtime(tmp_path, model=None)

    await record_model_switch(runtime, "s1", SWITCH)

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("opus", "claude-opus-5")


# ── the tty transcript ────────────────────────────────────────────────────────


def reply(model: str, message_id: str) -> dict[str, Any]:
    return {
        "type": "assistant",
        "message": {
            "id": message_id,
            "model": model,
            "content": [{"type": "text", "text": "reply"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 1},
        },
    }


def switched() -> dict[str, Any]:
    return {
        "type": "system",
        "subtype": "model_refusal_fallback",
        "originalModel": "claude-opus-5-6",
        "fallbackModel": "claude-opus-5",
    }


def picked(label: str) -> dict[str, Any]:
    return prompt(
        f"<local-command-stdout>Set model to `{label}` for this session"
        "</local-command-stdout>"
    )


class Transcript:
    def __init__(self, runtime: SessionRuntime, plugin: Any = None) -> None:
        self.source = FedSource()
        self.tailer = TranscriptTailer(
            session_id="s1",
            source=self.source,
            runtime=runtime,
            plugin=plugin or MagicMock(),
        )

    async def read(self, *records: dict[str, Any]) -> None:
        self.source.feed(jsonl(*records))
        await self.tailer._drain()


async def test_replies_after_a_switch_leave_the_choice(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    transcript = Transcript(runtime)

    await transcript.read(
        reply("claude-opus-5-6", "m1"), switched(), reply("claude-opus-5", "m2")
    )

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("opus", "claude-opus-5")
    assert switch_notes(runtime) == [NOTE]
    assert not any(
        "Model changed" in event.text for event in runtime.storage.list_events("s1")
    )


async def test_a_reply_from_the_chosen_model_ends_the_switch(
    tmp_path: Path,
) -> None:
    runtime = make_runtime(tmp_path)
    transcript = Transcript(runtime)

    await transcript.read(switched(), reply("claude-opus-5-6", "m1"))

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("opus", None)


@pytest.mark.parametrize(
    "label, model", [("Opus 5", "claude-opus-5"), ("Sonnet 5.6", "sonnet")]
)
async def test_a_model_picked_in_the_terminal_becomes_the_choice(
    tmp_path: Path, label: str, model: str
) -> None:
    runtime = make_runtime(tmp_path)
    transcript = Transcript(runtime)

    await transcript.read(switched(), picked(label))

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == (model, None)


async def test_prose_quoting_a_pick_is_no_pick(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    transcript = Transcript(runtime)

    await transcript.read(
        switched(),
        prompt("<local-command-stdout>Set model to `Opus 5`")
        | {"origin": {"kind": "human"}, "promptSource": "typed"},
    )

    assert session_of(runtime).fallback_model == "claude-opus-5"


# ── stream-json ───────────────────────────────────────────────────────────────


class Structured:
    def __init__(self, tmp_path: Path, model: str | None = "opus") -> None:
        self.runtime = make_runtime(tmp_path, "claude_cli", model)
        self.adapter = ClaudeCliAdapter(
            self.runtime._emit_adapter_event,
            on_session_update=self.runtime.session_update_callback(),
            on_model_switch=partial(record_model_switch, self.runtime),
        )
        stdin = MagicMock(drain=AsyncMock())
        stdin.is_closing.return_value = False
        self.state = ClaudeSessionState(
            session_id="s1",
            cwd="/tmp",
            process=SimpleNamespace(stdin=stdin, returncode=None),  # type: ignore[arg-type]
            claude_session_id="thread-1",
            stdout_task=asyncio.create_task(asyncio.sleep(0)),
            stderr_task=asyncio.create_task(asyncio.sleep(0)),
            wait_task=asyncio.create_task(asyncio.sleep(0)),
            model=model,
        )
        self.adapter._sessions["s1"] = self.state

    async def read(self, **record: Any) -> None:
        await self.adapter._dispatch(self.state, {"type": "system", **record})

    async def switch(self, fallback: str = "claude-opus-5") -> None:
        await self.read(
            subtype="model_refusal_fallback",
            original_model="claude-opus-5-6",
            fallback_model=fallback,
        )


async def test_stream_json_records_a_switch_beside_the_choice(
    tmp_path: Path,
) -> None:
    claude = Structured(tmp_path)

    await claude.switch()
    await claude.read(subtype="init", model="claude-opus-5")

    assert claude.state.model == "opus"
    session = session_of(claude.runtime)
    assert (session.model, session.fallback_model) == ("opus", "claude-opus-5")
    assert switch_notes(claude.runtime) == [NOTE]


async def test_stream_json_resolves_to_the_id_claude_gave(tmp_path: Path) -> None:
    claude = Structured(tmp_path, "fable")

    await claude.read(
        subtype="model_refusal_fallback",
        original_model="claude-fable-5-2",
        fallback_model="claude-opus-5-6",
    )

    session = session_of(claude.runtime)
    assert (session.fallback_model, session.resolved_model) == (
        "opus",
        "claude-opus-5-6",
    )
    assert claude.state.resolved_model == "claude-opus-5-6"


async def test_choosing_the_running_model_records_what_runs_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = Structured(tmp_path)
    await claude.switch()
    await claude.read(subtype="init", model="claude-opus-5")
    monkeypatch.setattr(claude.adapter, "_send_control_request", AsyncMock())
    plugin = claude.runtime.registry.for_transport("claude_cli")
    assert isinstance(plugin, ClaudeCodePlugin)
    monkeypatch.setattr(plugin, "adapter", claude.adapter)

    await claude.runtime.set_model("s1", "claude-opus-5")
    await claude.read(subtype="init", model="claude-opus-5")

    session = session_of(claude.runtime)
    assert (session.model, session.fallback_model, session.resolved_model) == (
        "claude-opus-5",
        None,
        "claude-opus-5",
    )


async def test_usage_after_a_mid_turn_switch_back_keeps_its_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = Structured(tmp_path)
    await claude.switch()
    recorded = AsyncMock()
    monkeypatch.setattr(claude.adapter, "_on_token_usage", recorded)
    monkeypatch.setattr(claude.adapter, "_send_control_request", AsyncMock())
    await claude.adapter.set_model("s1", "opus")

    await claude.adapter._dispatch(
        claude.state,
        {
            "type": "assistant",
            "message": {
                "id": "m1",
                "model": "claude-opus-5",
                "content": [],
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        },
    )

    assert recorded.await_args is not None
    assert recorded.await_args.args[1].model == "claude-opus-5"


async def test_an_init_on_another_model_ends_the_switch(tmp_path: Path) -> None:
    claude = Structured(tmp_path)
    await claude.switch()

    await claude.read(subtype="init", model="claude-opus-5-6")

    assert claude.state.fallback_model is None
    assert session_of(claude.runtime).fallback_model is None


@pytest.mark.parametrize("model", ["opus", None], ids=["chosen", "default"])
async def test_effort_changes_before_a_reply_relaunch_with_the_chosen_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: str | None,
) -> None:
    claude = Structured(tmp_path, model)
    # Another family, whose reports an unswitched session would take as its model.
    await claude.switch("claude-sonnet-5-6")
    await claude.read(subtype="init", model="claude-sonnet-5-6")
    launched: list[str | None] = []

    async def spawned(*_: Any, model: str | None, **__: Any) -> None:
        launched.append(model)
        claude.state.model = model
        claude.adapter._sessions["s1"] = claude.state

    monkeypatch.setattr(claude.adapter, "terminate_session", AsyncMock())
    monkeypatch.setattr(claude.adapter, "_spawn", spawned)

    await claude.adapter.set_effort("s1", "high")
    await claude.adapter.set_effort("s1", "low")

    assert session_of(claude.runtime).model == "opus"
    assert launched == ["opus", "opus"]


async def test_a_switch_recorded_while_the_effort_changes_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path, "claude_cli")
    plugin = runtime.registry.for_transport("claude_cli")
    assert isinstance(plugin, ClaudeCodePlugin)

    async def applying(*_: Any) -> None:
        await record_model_switch(runtime, "s1", SWITCH)

    monkeypatch.setattr(plugin, "adapter", MagicMock(set_effort=applying))

    await plugin.apply_effort(runtime, session_of(runtime), "high")

    assert session_of(runtime).fallback_model is None


# ── relaunch and reply ────────────────────────────────────────────────────────


async def test_setting_a_model_ends_the_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    await record_model_switch(runtime, "s1", SWITCH)
    monkeypatch.setattr(ClaudeTtyPlugin, "apply_model", AsyncMock())
    monkeypatch.setattr(
        "waypoint.backends.claude_tty.plugin.detect_claude_cli_version",
        lambda *_args: None,
    )

    await runtime.set_model("s1", "opus")

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("opus", None)
    # The fallback model is not shown as running until a reply says what does.
    assert session.resolved_model is None


async def test_the_answer_reply_carries_the_returned_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    runtime.storage.create_session(make_session(runtime.settings, "claude_tty"))

    async def answered(*_: Any) -> SessionRecord:
        runtime.questions.hand_back("s1", "the message")
        return session_of(runtime)

    monkeypatch.setattr(runtime, "answer_question", answered)
    async with _client(app) as client:
        reply = await client.post(
            "/api/sessions/s1/answer-question", json={"answer": "a"}, headers=auth
        )

    assert reply.json()["returned_input"] == "the message"
    assert runtime.questions.take_handed_back("s1") is None
