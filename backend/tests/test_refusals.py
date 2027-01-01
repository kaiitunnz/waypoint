"""Refusals a client can act on carry a code beside their unchanged detail."""

from pathlib import Path

import pytest

from test_pending_questions import FakeQuestionPlugin, make_runtime
from waypoint.refusals import RefusalError
from waypoint.transports.base import InputBlockedError


def test_blocked_input_names_what_it_waits_for() -> None:
    error = InputBlockedError()
    assert error.status_code == 409
    assert error.body() == {
        "detail": "the session is waiting on a dialog; respond to it first",
        "code": "waiting-on-dialog",
    }


def test_reply_to_a_closed_question_says_so(tmp_path: Path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path, monkeypatch, FakeQuestionPlugin())
    for tool_use_id in (None, "toolu_gone"):
        with pytest.raises(RefusalError) as refused:
            runtime.questions.resolve_open("s1", tool_use_id)
        assert refused.value.body()["code"] == "request-closed"
        assert refused.value.body()["session_id"] == "s1"
