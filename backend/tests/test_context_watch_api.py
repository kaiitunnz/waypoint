"""The ``/api/.../context-watch`` surface."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from waypoint.api import create_app
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus
from waypoint.settings import Settings
from waypoint.storage import Storage

T, L = "target", "lead"


def _seed(storage: Storage, tmp_path: Path, session_id: str) -> None:
    now = datetime.now(UTC)
    raw_log = tmp_path / f"{session_id}.log"
    raw_log.touch()
    storage.create_session(
        SessionRecord(
            id=session_id,
            backend="claude_code",
            transport="claude_cli",
            source=SessionSource.MANAGED,
            title=session_id,
            cwd=str(tmp_path),
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(raw_log),
            structured_log_path=str(raw_log),
        )
    )


class Api:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.app = create_app(Settings(data_dir=tmp_path / "data"))
        context = self.app.state.context
        for sid in (T, L):
            _seed(context.storage, tmp_path, sid)
        self.token = context.tokens.issue().token
        self.sent: list[tuple[str, str]] = []

        async def deliver(session_id: str, request: Any, origin: Any) -> Any:
            self.sent.append((session_id, request.text))
            return context.runtime.get_session(session_id)

        monkeypatch.setattr(context.runtime.held, "deliver", deliver)

    async def call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            return await client.request(
                method,
                path,
                headers={"Authorization": f"Bearer {self.token}"},
                **kw,
            )


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Api:
    return Api(tmp_path, monkeypatch)


async def test_every_route_needs_a_token(api: Api) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url="http://test"
    ) as client:
        for method, path in (
            ("GET", f"/api/sessions/{T}/context-watch"),
            ("POST", f"/api/sessions/{T}/context-watch"),
            ("PATCH", f"/api/sessions/{T}/context-watch"),
            ("DELETE", f"/api/sessions/{T}/context-watch"),
            ("PUT", f"/api/sessions/{T}/context-watch/phase"),
            ("POST", f"/api/sessions/{T}/context-watch/compact"),
            ("POST", f"/api/sessions/{T}/context-watch/park"),
            ("GET", "/api/context-watches"),
        ):
            assert (await client.request(method, path)).status_code == 401, path


async def test_start_get_list_and_stop(api: Api) -> None:
    missing = await api.call("GET", f"/api/sessions/{T}/context-watch")
    assert missing.status_code == 404

    started = await api.call(
        "POST",
        f"/api/sessions/{T}/context-watch",
        json={"lead_id": L, "first": 0.5, "second": 0.8, "handoff": "n.md"},
    )
    assert started.status_code == 201
    body = started.json()
    assert body["target_id"] == T and body["config"]["first"] == 0.5
    assert body["phase"]["phase"] == "normal" and body["level"] == "armed"
    assert [p["name"] for p in body["prompts"]][:2] == ["alert", "pair_alert"]

    assert (
        await api.call("POST", f"/api/sessions/{T}/context-watch", json={"lead_id": L})
    ).status_code == 409
    assert (await api.call("GET", f"/api/sessions/{T}/context-watch")).json()["config"][
        "handoff"
    ] == "n.md"

    listed = (await api.call("GET", "/api/context-watches")).json()["watches"]
    assert [w["target_id"] for w in listed] == [T]
    assert (
        await api.call("GET", "/api/context-watches", params={"lead": "other"})
    ).json() == {"watches": []}
    assert (await api.call("GET", "/api/context-watches", params={"lead": L})).json()[
        "watches"
    ][0]["target_id"] == T

    session = (await api.call("GET", f"/api/sessions/{T}")).json()["session"]
    assert session["context_watch"]["lead_id"] == L
    assert "prompts" not in session["context_watch"]

    stopped = await api.call("DELETE", f"/api/sessions/{T}/context-watch")
    assert stopped.status_code == 204
    assert (
        await api.call("DELETE", f"/api/sessions/{T}/context-watch")
    ).status_code == 404
    session = (await api.call("GET", f"/api/sessions/{T}")).json()["session"]
    assert session["context_watch"] is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"lead_id": "ghost"}, 404),
        ({"lead_id": L, "first": 0.9, "second": 0.5}, 422),
        ({"lead_id": L, "prompts": {"alert": "{nope}"}}, 422),
        ({"lead_id": ""}, 422),
    ],
)
async def test_a_watch_that_cannot_start_is_refused(
    api: Api, body: dict[str, Any], code: int
) -> None:
    resp = await api.call("POST", f"/api/sessions/{T}/context-watch", json=body)
    assert resp.status_code == code
    assert (
        await api.call("GET", f"/api/sessions/{T}/context-watch")
    ).status_code == 404


async def test_patch_changes_only_the_fields_given(api: Api) -> None:
    await api.call(
        "POST",
        f"/api/sessions/{T}/context-watch",
        json={"lead_id": L, "handoff": "n.md", "prompts": {"alert": "a {pct}"}},
    )
    patched = await api.call(
        "PATCH", f"/api/sessions/{T}/context-watch", json={"first": 0.4}
    )
    assert patched.status_code == 200
    config = patched.json()["config"]
    assert (config["first"], config["second"], config["handoff"]) == (0.4, 0.7, "n.md")
    cleared = (
        await api.call(
            "PATCH",
            f"/api/sessions/{T}/context-watch",
            json={"handoff": None, "prompts": {"alert": None}},
        )
    ).json()["config"]
    assert cleared["handoff"] is None and cleared["prompts"] == {}
    bad = await api.call(
        "PATCH", f"/api/sessions/{T}/context-watch", json={"prompts": {"x": "y"}}
    )
    assert bad.status_code == 422


async def test_phase_hold_and_release(api: Api) -> None:
    await api.call("POST", f"/api/sessions/{T}/context-watch", json={"lead_id": L})
    held = await api.call(
        "PUT", f"/api/sessions/{T}/context-watch/phase", json={"phase": "user-held"}
    )
    assert held.status_code == 200 and held.json()["phase"]["phase"] == "user-held"
    assert (await api.call("GET", f"/api/sessions/{T}")).json()["session"][
        "context_watch"
    ]["phase"] == "user-held"
    released = await api.call(
        "PUT", f"/api/sessions/{T}/context-watch/phase", json={"phase": "normal"}
    )
    assert released.json()["phase"]["phase"] == "normal"
    bad = await api.call(
        "PUT", f"/api/sessions/{T}/context-watch/phase", json={"phase": "nope"}
    )
    assert bad.status_code == 422


async def test_compact_and_park_send_through_the_agent_path(api: Api) -> None:
    await api.call("POST", f"/api/sessions/{T}/context-watch", json={"lead_id": L})
    parked = await api.call(
        "POST", f"/api/sessions/{T}/context-watch/park", json={"level": "first"}
    )
    assert parked.status_code == 200 and parked.json()["park"] == "delivered"
    assert api.sent[0][0] == T and api.sent[0][1].startswith("[wp-msg from=lead")
    api.sent.clear()
    compacted = await api.call(
        "POST",
        f"/api/sessions/{T}/context-watch/compact",
        json={"grounding": "proceed"},
    )
    assert compacted.status_code == 200
    assert [text for _, text in api.sent] == [
        "/compact",
        "Ground yourself comprehensively and proceed",
    ]
    assert compacted.json()["compact"] == "delivered"
    again = await api.call(
        "POST",
        f"/api/sessions/{T}/context-watch/compact",
        json={"grounding": "proceed"},
    )
    assert again.status_code == 409 and "just now" in again.json()["detail"]
    forced = await api.call(
        "POST",
        f"/api/sessions/{T}/context-watch/compact",
        json={"grounding": "proceed", "force": True},
    )
    assert forced.status_code == 200 and forced.json()["compact"] == "delivered"
    bad_level = await api.call(
        "POST", f"/api/sessions/{T}/context-watch/park", json={"level": "third"}
    )
    assert bad_level.status_code == 422


async def test_unknown_session_is_a_404_everywhere(api: Api) -> None:
    for method, suffix, body in (
        ("PATCH", "", {"first": 0.5}),
        ("PUT", "/phase", {"phase": "normal"}),
        ("POST", "/compact", {"grounding": "proceed"}),
        ("POST", "/park", {"level": "first"}),
    ):
        resp = await api.call(
            method, f"/api/sessions/ghost/context-watch{suffix}", json=body
        )
        assert resp.status_code == 404, suffix
