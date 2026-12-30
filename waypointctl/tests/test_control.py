import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from waypointctl import commands
from waypointctl.config import StackConfig
from waypointctl.control import ControlServer
from waypointctl.services import ServiceResult, ServiceStatus
from waypointctl.stack import WaypointStack


class _StubService:
    log_path = Path(os.devnull)

    def __init__(self, name: str, state: str = "running") -> None:
        self.name = name
        self.state = state
        self.configured = True
        self.conflict = lambda: None
        self.running = False
        self.calls: list[str] = []

    def port_taken(self) -> str | None:
        return None

    def launch(self, log, *, keep_log_from=None):  # type: ignore[no-untyped-def]
        log("stdout", f"start {self.name}")
        self.calls.append("start")
        self.state = "running"
        return ServiceResult(ok=True)

    def start(self, log):  # type: ignore[no-untyped-def]
        return self.launch(log)

    def stop(self, log):  # type: ignore[no-untyped-def]
        log("stdout", f"stop {self.name}")
        self.calls.append("stop")
        self.state = "stopped"
        return ServiceResult(ok=True)

    def status(self) -> ServiceStatus:
        if self.state == "running":
            return ServiceStatus(
                name=self.name, state="running", pid=123, port=8787, health="healthy"
            )
        return ServiceStatus(name=self.name, state="stopped")


def _build_stack(tmp_path: Path, preview: bool = False) -> WaypointStack:
    home = tmp_path / "repo"
    home.mkdir(exist_ok=True)
    config = StackConfig(
        home=home,
        state_dir=tmp_path / "state",
        backend_host="127.0.0.1",
        backend_port=8787,
        backend_config=home / "backend" / "waypoint.yaml",
        backend_data_dir=tmp_path / "state" / "backend-data",
        frontend_host="127.0.0.1",
        frontend_port=3000,
        frontend_dev=False,
        start_timeout=1,
        uv_cache_dir=tmp_path / "state" / "uv-cache",
        force_frontend_build=False,
        caffeinate=False,
        control_host="127.0.0.1",
        control_port=0,
        child_env={},
        frontend_preview_port=3001 if preview else None,
    )
    stack = WaypointStack(config)
    stack.backend = _StubService("backend")  # type: ignore[assignment]
    stack.frontend = _StubService("frontend")  # type: ignore[assignment]
    stack.caffeinate = _StubService("caffeinate", state="stopped")  # type: ignore[assignment]
    if preview:
        stack.frontend_preview = _StubService("frontend-preview")  # type: ignore[assignment]
    return stack


PASSWORD = "s3cret"


def _serve(stack: WaypointStack, password: str | None) -> tuple[ControlServer, int]:
    server = ControlServer(("127.0.0.1", 0), stack, password)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
    thread.start()
    return server, port


@contextmanager
def _running(stack: WaypointStack) -> Iterator[tuple[ControlServer, int]]:
    server, port = _serve(stack, PASSWORD)
    try:
        yield server, port
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def control_with_preview(
    tmp_path: Path,
) -> Iterator[tuple[ControlServer, int, str]]:
    with _running(_build_stack(tmp_path, preview=True)) as (server, port):
        yield server, port, PASSWORD


@pytest.fixture
def control(tmp_path: Path) -> Iterator[tuple[ControlServer, int, str]]:
    with _running(_build_stack(tmp_path)) as (server, port):
        yield server, port, PASSWORD


def _request(
    port: int, path: str, method: str = "GET", token: str | None = None, body=None
) -> tuple[int, dict]:
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, (json.loads(raw) if raw else {})


def _login(port: int, password: str) -> str:
    status, body = _request(port, "/api/login", "POST", body={"password": password})
    assert status == 200
    return body["token"]


# ── unauthenticated surface ──────────────────────────────────────────
def test_page_and_health(control: tuple[ControlServer, int, str]) -> None:
    _, port, _ = control
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
        assert resp.status == 200
        assert "WAYPOINT" in resp.read().decode("utf-8")
    status, body = _request(port, "/health")
    assert status == 200 and body["status"] == "ok"


# ── auth ──────────────────────────────────────────────────────────────
def test_login_wrong_password(control: tuple[ControlServer, int, str]) -> None:
    _, port, _ = control
    status, _ = _request(port, "/api/login", "POST", body={"password": "nope"})
    assert status == 401


def test_login_lockout_after_repeated_failures(
    control: tuple[ControlServer, int, str],
) -> None:
    _, port, _ = control
    for _ in range(5):
        _request(port, "/api/login", "POST", body={"password": "nope"})
    status, body = _request(port, "/api/login", "POST", body={"password": "s3cret"})
    assert status == 429
    assert "attempts" in body["error"]


@pytest.mark.parametrize("password", ["", "change-me", None])
def test_insecure_password_disables_control(
    tmp_path: Path, password: str | None
) -> None:
    stack = _build_stack(tmp_path)
    server, port = _serve(stack, password)
    try:
        status, body = _request(
            port, "/api/login", "POST", body={"password": "anything"}
        )
        assert status == 503
        assert "WAYPOINT_PASSWORD" in body["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_protected_endpoints_require_token(
    control: tuple[ControlServer, int, str],
) -> None:
    _, port, _ = control
    for path in ("/api/status", "/api/logs"):
        status, _ = _request(port, path)
        assert status == 401
    status, _ = _request(
        port, "/api/action", "POST", body={"action": "restart", "target": "frontend"}
    )
    assert status == 401


# ── status & logs ──────────────────────────────────────────────────────
def test_status_reports_services(control: tuple[ControlServer, int, str]) -> None:
    _, port, password = control
    token = _login(port, password)
    status, body = _request(port, "/api/status", token=token)
    assert status == 200
    names = {s["name"] for s in body["services"]}
    assert {"backend", "frontend"} <= names
    assert body["ops"] == []


def test_logs_unknown_target_rejected(
    control: tuple[ControlServer, int, str],
) -> None:
    _, port, password = control
    token = _login(port, password)
    status, _ = _request(port, "/api/logs?target=teleporter", token=token)
    assert status == 400


# ── actions ─────────────────────────────────────────────────────────────
def test_action_invalid_inputs_rejected(
    control: tuple[ControlServer, int, str],
) -> None:
    _, port, password = control
    token = _login(port, password)
    status, _ = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "explode", "target": "frontend"},
    )
    assert status == 400
    status, _ = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "restart", "target": "teleporter"},
    )
    assert status == 400


def test_action_restart_runs_async_and_records_op(
    control: tuple[ControlServer, int, str],
) -> None:
    server, port, password = control
    token = _login(port, password)
    status, body = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "restart", "target": "frontend"},
    )
    assert status == 202 and body["accepted"] is True

    server.join_op(timeout=5)
    status, body = _request(port, "/api/status", token=token)
    ops = {op["key"]: op for op in body["ops"]}
    assert ops["frontend"]["action"] == "restart"
    assert ops["frontend"]["target"] == "frontend" and ops["frontend"]["state"] == "ok"
    assert server.stack.frontend.calls == ["stop", "start"]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/action", {"action": "restart", "target": "backend"}),
        ("/api/action", {"action": "start", "target": "frontend"}),
        ("/api/redeploy", {"channel": "current"}),
    ],
)
def test_a_start_or_restart_during_another_is_refused_with_what_runs(
    control: tuple[ControlServer, int, str], path: str, body: dict[str, str]
) -> None:
    server, port, password = control
    token = _login(port, password)
    held = server.stack.begin("restart", "all")
    held.phase("building frontend")

    status, response = _request(port, path, "POST", token=token, body=body)

    assert status == 409
    assert "restart all is already running (building frontend)" in response["error"]
    held.finish()
    assert server.ops_snapshot() == []


def test_a_redeploy_that_may_be_stuck_is_refused_with_the_way_out(
    control: tuple[ControlServer, int, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, port, password = control
    token = _login(port, password)
    release = threading.Event()
    monkeypatch.setattr(
        "waypointctl.control.run_update", lambda *_args, **_kwargs: release.wait(10)
    )
    _request(port, "/api/redeploy", "POST", token=token, body={"channel": "stable"})

    status, body = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "restart", "target": "all"},
    )
    release.set()
    server.join_op(timeout=10)

    assert status == 409
    assert "run waypointctl daemon restart if it is stuck" in body["error"]


def test_a_stop_is_taken_while_an_operation_runs(
    control: tuple[ControlServer, int, str],
) -> None:
    server, port, password = control
    token = _login(port, password)
    held = server.stack.begin("restart", "all")

    status, _ = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "stop", "target": "frontend"},
    )
    server.join_op(timeout=5)

    assert status == 202
    assert server.stack.frontend.calls == ["stop"]  # type: ignore[attr-defined]
    assert held.cancelled_by() == "stop frontend"
    _, body = _request(port, "/api/status", token=token)
    assert body["operation"]["action"] == "restart"
    held.finish()
    _, body = _request(port, "/api/status", token=token)
    assert body["operation"]["ended"] is True and body["operation"]["error"] is None


def test_status_reports_an_operation_that_ended_during_the_probes_as_ended(
    control: tuple[ControlServer, int, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, port, password = control
    token = _login(port, password)
    held = server.stack.begin("restart", "all")

    def finish_while_probing(_stack: object) -> list[object]:
        held.finish()
        return []

    monkeypatch.setattr(commands, "status_payload", finish_while_probing)

    _, body = _request(port, "/api/status", token=token)

    assert body["operation"]["ended"] is True


def test_a_stop_keeps_the_record_of_the_operation_it_cuts_into(
    control: tuple[ControlServer, int, str],
) -> None:
    server, port, password = control
    token = _login(port, password)
    server._set_op("frontend", "restart", "frontend", "running", "")

    _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "stop", "target": "frontend"},
    )
    server.join_op(timeout=5)

    ops = {op["key"]: op for op in server.ops_snapshot()}
    assert ops["frontend"]["action"] == "restart"
    assert ops["stop-frontend"]["state"] == "ok"


# ── redeploy ─────────────────────────────────────────────────────────────
def test_redeploy_invalid_channel_rejected(
    control: tuple[ControlServer, int, str],
) -> None:
    _, port, password = control
    token = _login(port, password)
    status, _ = _request(
        port, "/api/redeploy", "POST", token=token, body={"channel": "beta"}
    )
    assert status == 400
    status, _ = _request(port, "/api/redeploy", "POST", token=token, body={})
    assert status == 400


def test_redeploy_current_restarts_without_git(
    control: tuple[ControlServer, int, str],
) -> None:
    server, port, password = control
    token = _login(port, password)
    status, body = _request(
        port, "/api/redeploy", "POST", token=token, body={"channel": "current"}
    )
    assert status == 202 and body["target"] == "current"

    server.join_op(timeout=5)
    _, body = _request(port, "/api/status", token=token)
    ops = {op["key"]: op for op in body["ops"]}
    assert ops["all"]["action"] == "redeploy" and ops["all"]["target"] == "current"
    assert ops["all"]["state"] == "ok"
    # `current` restarts the checked-out tree, no git update involved.
    assert server.stack.frontend.calls == ["stop", "start"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("channel", ["stable", "nightly"])
def test_redeploy_update_channel_fails_safe_outside_git(
    control: tuple[ControlServer, int, str], channel: str
) -> None:
    server, port, password = control
    token = _login(port, password)
    status, body = _request(
        port, "/api/redeploy", "POST", token=token, body={"channel": channel}
    )
    assert status == 202 and body["target"] == channel

    server.join_op(timeout=10)
    _, body = _request(port, "/api/status", token=token)
    ops = {op["key"]: op for op in body["ops"]}
    # The stub home is not a git checkout, so the update step fails cleanly
    # and the stack is left untouched.
    assert ops["all"]["action"] == "redeploy" and ops["all"]["target"] == channel
    assert ops["all"]["state"] == "failed"
    assert server.stack.frontend.calls == []  # type: ignore[attr-defined]
    assert body["operation"]["action"] == "redeploy"
    assert body["operation"]["error"].startswith("update failed: ")


def test_a_full_stop_during_a_redeploy_update_leaves_no_failure(
    control: tuple[ControlServer, int, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, port, password = control
    token = _login(port, password)

    def stopped_while_updating(_home: Path, **_kwargs: object) -> None:
        server.stack.stop(lambda *_: None)
        raise RuntimeError("the checkout went away")

    monkeypatch.setattr("waypointctl.control.run_update", stopped_while_updating)

    _request(port, "/api/redeploy", "POST", token=token, body={"channel": "stable"})
    server.join_op(timeout=10)

    _, body = _request(port, "/api/status", token=token)
    assert body["ops"][0]["state"] == "failed"
    assert body["operation"] is None


# ── frontend preview ─────────────────────────────────────────────────────
def test_status_lists_the_preview_only_when_active(
    control: tuple[ControlServer, int, str],
    control_with_preview: tuple[ControlServer, int, str],
) -> None:
    for (_, port, password), expected in (
        (control, {"backend", "frontend"}),
        (control_with_preview, {"backend", "frontend", "frontend-preview"}),
    ):
        token = _login(port, password)
        status, body = _request(port, "/api/status", token=token)
        assert status == 200
        names = {svc["name"] for svc in body["services"]}
        assert names == expected
        assert all("variant" in svc for svc in body["services"])


def test_preview_action_runs_only_the_preview(
    control_with_preview: tuple[ControlServer, int, str],
) -> None:
    server, port, password = control_with_preview
    token = _login(port, password)

    status, _ = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "restart", "target": "frontend-preview"},
    )

    assert status == 202
    server.join_op(timeout=5)
    assert server.stack.frontend_preview.calls == ["stop", "start"]  # type: ignore[attr-defined]
    assert server.stack.frontend.calls == []  # type: ignore[attr-defined]
    _, body = _request(port, "/api/status", token=token)
    assert {op["key"] for op in body["ops"]} == {"frontend-preview"}


def test_action_on_an_unconfigured_preview_is_rejected(
    control: tuple[ControlServer, int, str],
) -> None:
    server, port, password = control
    token = _login(port, password)

    status, body = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "start", "target": "frontend-preview"},
    )

    assert status == 400
    assert "WAYPOINT_STACK_FRONTEND_PREVIEW_PORT" in body["error"]
    assert server.ops_snapshot() == []


def test_a_running_preview_without_a_config_port_can_be_stopped(
    tmp_path: Path,
) -> None:
    stack = _build_stack(tmp_path)
    orphan = _StubService("frontend-preview")
    orphan.configured = False
    orphan.running = True
    stack.frontend_preview = orphan  # type: ignore[assignment]
    with _running(stack) as (server, port):
        token = _login(port, PASSWORD)
        _, body = _request(port, "/api/status", token=token)
        assert "frontend-preview" in {svc["name"] for svc in body["services"]}

        status, _ = _request(
            port,
            "/api/action",
            "POST",
            token=token,
            body={"action": "stop", "target": "frontend-preview"},
        )
        assert status == 202
        server.join_op(timeout=5)
        assert orphan.calls == ["stop"]

        # It can't be started or restarted without a configured port.
        status, body = _request(
            port,
            "/api/action",
            "POST",
            token=token,
            body={"action": "restart", "target": "frontend-preview"},
        )
        assert status == 400
        assert "WAYPOINT_STACK_FRONTEND_PREVIEW_PORT" in body["error"]


def test_a_conflicting_preview_restart_is_rejected_before_it_runs(
    control_with_preview: tuple[ControlServer, int, str],
) -> None:
    server, port, password = control_with_preview
    server.stack.frontend_preview.conflict = lambda: "run restart frontend"  # type: ignore[attr-defined]
    token = _login(port, password)

    status, body = _request(
        port,
        "/api/action",
        "POST",
        token=token,
        body={"action": "restart", "target": "frontend-preview"},
    )

    assert status == 400
    assert body["error"] == "run restart frontend"
    assert server.stack.frontend_preview.calls == []  # type: ignore[attr-defined]
    assert server.ops_snapshot() == []


def test_preview_log_target_is_served(
    control_with_preview: tuple[ControlServer, int, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = tmp_path / "logstate"
    (state / "logs").mkdir(parents=True)
    (state / "logs" / "frontend-preview.log").write_text("one\ntwo\n")
    monkeypatch.setenv("WAYPOINTCTL_STATE_DIR", str(state))
    _, port, password = control_with_preview
    token = _login(port, password)

    status, body = _request(port, "/api/logs?target=frontend-preview&n=10", token=token)

    assert status == 200
    assert body["lines"] == ["one", "two"]
