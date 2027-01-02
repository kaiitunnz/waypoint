"""Thin HTTP client for a running Waypoint backend.

Used by the ``waypoint`` CLI (and the personal assistant, which shells out
to it) to manage a running server over its API. Auth resolves, in order:
``WAYPOINT_TOKEN`` env, the server-issued local token file, then a password
login (caching the result to the token file).
"""

import json
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import ExitStack
from email.message import Message
from pathlib import Path
from typing import Any, Self, TypedDict
from urllib.parse import quote

import httpx
from websockets.asyncio.client import connect as ws_connect

from waypoint.cli_token import cli_token_path, write_cli_token
from waypoint.schemas import TokenKind
from waypoint.settings import Settings


class _Unset:
    """Sentinel distinguishing an omitted argument from an explicit ``None``.

    A launch-settings PATCH must be able to send ``account_profile_id: null`` to
    *clear* a profile, separately from omitting the field to leave it unchanged
    — the runtime keys that decision off ``model_fields_set``. A plain ``None``
    default can't express both, so callers pass ``_UNSET`` for "leave unchanged".
    """

    def __repr__(self) -> str:
        return "_UNSET"


_UNSET: Any = _Unset()

# The server waits for a booting pane and confirms the submit before answering a
# request that types into one.
_SEND_TIMEOUT_SECONDS = 120.0
# Longer than everything this server does for a send over a link.
_LINKED_SEND_TIMEOUT_SECONDS = 180.0
LINK_REFUSAL = "A link cannot do that: it can list, read and send."
# A compaction command sends up to two messages and one alert in the request.
_COMPACT_TIMEOUT_SECONDS = 3 * _SEND_TIMEOUT_SECONDS + 30
# A slow disk must not report a failure for a post that goes through.
_POST_FILES_TIMEOUT_SECONDS = 300.0
# The server checks a worktree out before it launches in it, which a slow disk
# stretches to minutes, and a launch reported as failed would run unheeded.
_WORKTREE_LAUNCH_TIMEOUT_SECONDS = 600.0


class WorktreeRequest(TypedDict):
    """The worktree a launch asks the server to make."""

    repo: str
    branch: str
    base: str | None


class WaypointError(RuntimeError):
    """Raised for transport failures and non-2xx API responses.

    ``status_code`` is the HTTP status for a non-2xx response, or ``None`` for
    a transport-level failure (so callers can distinguish e.g. a 404 from an
    unreachable server). ``detail`` is the reason an error response gives as text.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


def _error_detail(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail if isinstance(detail, str) else None


def split_address(value: str) -> tuple[str, str | None]:
    """A session id, and the linked server an ``id@server`` address names."""
    session_id, separator, server = value.partition("@")
    return session_id, server if separator else None


def _names_a_linked_session(path: str) -> bool:
    parts = path.split("/")
    return parts[1:3] == ["api", "sessions"] and any(
        mark in part for part in parts[3:4] for mark in ("@", "%40")
    )


def _may_have_arrived(error: WaypointError) -> bool:
    """Whether the server may have acted on the request that raised ``error``."""
    if error.status_code is not None:
        return error.status_code >= 500
    cause = error.__cause__
    return isinstance(cause, httpx.HTTPError) and not isinstance(
        cause, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
    )


def websocket_url(http_base_url: str, path: str, *, token: str) -> str:
    """Derive a ``ws(s)://`` URL with the auth token as a query param.

    The CLI authenticates the WebSocket endpoints by token query param rather
    than an ``Authorization`` header, so the resolved token is appended here.
    """
    scheme = "wss" if http_base_url.startswith("https") else "ws"
    host = http_base_url.split("://", 1)[-1].rstrip("/")
    return f"{scheme}://{host}{path}?token={quote(token)}"


def session_status_from_envelope(envelope: Mapping[str, Any]) -> str | None:
    """Status from a ``session_state`` envelope, or ``None`` for other types."""
    if envelope.get("type") != "session_state":
        return None
    payload = envelope.get("payload", {})
    session = payload.get("session") if isinstance(payload, Mapping) else None
    if not isinstance(session, Mapping):
        return None
    status = session.get("status")
    return status if isinstance(status, str) else None


def is_event_envelope(envelope: Mapping[str, Any]) -> bool:
    """Whether the envelope carries a transcript event (vs. a state update)."""
    return envelope.get("type") == "event"


def _content_disposition_filename(response: httpx.Response, fallback: str) -> str:
    """The file name a response's Content-Disposition header gives, or
    ``fallback``. Only a bare name is returned, never a path."""
    message = Message()
    message["content-disposition"] = response.headers.get("content-disposition", "")
    name = Path(message.get_filename() or "").name
    return fallback if name in ("", "..") else name


def _upload_name(path: Path) -> str:
    """The name ``path`` is uploaded under. One that is not UTF-8 gets
    replacement characters, as a multipart header cannot carry its bytes."""
    return os.fsencode(path.name).decode("utf-8", "replace")


def base_url(settings: Settings) -> str:
    # The CLI runs on the same host as the server; a wildcard bind address
    # isn't connectable, so dial loopback instead.
    host = settings.host
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{settings.port}"


def _delivered_or_held(payload: dict[str, Any]) -> dict[str, Any]:
    """The session a send answered with, flagged as held where the target queued it."""
    session: dict[str, Any] = payload["session"]
    if "held_message" in payload:
        return {
            **session,
            "send": "held",
            "held_message_id": payload["held_message"]["id"],
        }
    return session


def _linked_path(server: str, session_id: str) -> str:
    return f"/api/linked/{quote(server, safe='')}/sessions/{quote(session_id, safe='')}"


class WaypointClient:
    def __init__(
        self,
        settings: Settings,
        *,
        token: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self._token = token
        self._client = client or httpx.Client(base_url=base_url(settings), timeout=30.0)
        self._owns_client = client is None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # ── auth ────────────────────────────────────────────────────────────

    def token(self) -> str:
        if self._token is None:
            self._token = self._resolve_token()
        return self._token

    def _resolve_token(self) -> str:
        env_token = os.environ.get("WAYPOINT_TOKEN")
        if env_token:
            return env_token
        return self._cached_token() or self._login()

    def _cached_token(self) -> str | None:
        try:
            cached = cli_token_path(self.settings).read_text(encoding="utf-8")
        except OSError:
            return None
        return cached.strip() or None

    def _login(self) -> str:
        password = os.environ.get("WAYPOINT_PASSWORD") or self.settings.password
        try:
            response = self._client.post(
                "/api/auth/login",
                json={"password": password, "client": TokenKind.CLI},
            )
        except httpx.HTTPError as exc:
            raise WaypointError(f"cannot reach Waypoint API: {exc}") from exc
        if response.status_code != httpx.codes.OK:
            raise WaypointError(
                "login failed (set WAYPOINT_PASSWORD or WAYPOINT_TOKEN): "
                f"{response.status_code}"
            )
        token = str(response.json()["token"])
        self._token = token
        try:
            write_cli_token(self.settings, token)
        except OSError:
            pass
        return token

    def _request(
        self, method: str, path: str, *, query_token: bool = False, **kwargs: Any
    ) -> httpx.Response:
        """Call the API signed in. ``query_token`` also puts the token in the
        address, for a route that reads it there."""
        if _names_a_linked_session(path):
            # Never taken for a local session of the same id.
            raise WaypointError(LINK_REFUSAL)
        params: dict[str, Any] | None = kwargs.pop("params", None)

        def send() -> httpx.Response:
            token = self.token()
            return self._client.request(
                method,
                path,
                headers={"Authorization": f"Bearer {token}"},
                params={**(params or {}), "token": token} if query_token else params,
                **kwargs,
            )

        try:
            response = send()
            # A token that no longer works gives way to the one in the file,
            # which the server keeps valid, and then to a login.
            if response.status_code == httpx.codes.UNAUTHORIZED:
                cached = self._cached_token()
                if cached and cached != self._token:
                    self._token = cached
                    response = send()
            if response.status_code == httpx.codes.UNAUTHORIZED:
                self._login()
                response = send()
        except httpx.HTTPError as exc:
            raise WaypointError(f"{method} {path} failed: {exc}") from exc
        if response.status_code >= httpx.codes.BAD_REQUEST:
            raise WaypointError(
                f"{method} {path} -> {response.status_code}: {response.text}",
                status_code=response.status_code,
                detail=_error_detail(response),
            )
        return response

    # ── linked servers ──────────────────────────────────────────────────

    def list_links(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("GET", "/api/links").json()
        return data

    def linked_sessions(self, server: str) -> list[dict[str, Any]]:
        path = f"/api/linked/{quote(server, safe='')}/sessions"
        data: list[dict[str, Any]] = self._request("GET", path).json()["sessions"]
        return data

    def linked_session(self, server: str, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", _linked_path(server, session_id)
        ).json()["session"]
        return data

    def linked_events(
        self,
        server: str,
        session_id: str,
        *,
        messages: int | None = None,
        before_sequence: int | None = None,
    ) -> dict[str, Any]:
        params = {
            key: value
            for key, value in (
                ("messages", messages),
                ("before_sequence", before_sequence),
            )
            if value is not None
        }
        data: dict[str, Any] = self._request(
            "GET", f"{_linked_path(server, session_id)}/events", params=params
        ).json()
        return data

    def linked_send(
        self,
        server: str,
        session_id: str,
        text: str,
        *,
        message_id: str,
        sender_session_id: str | None = None,
        reply: bool | None = None,
    ) -> dict[str, Any]:
        """Send over a link. The outcome says ``unknown`` where the message may
        have arrived; only a repeat with the same ``message_id`` is safe then."""
        body = {
            "message_id": message_id,
            "text": text,
            "sender_session_id": sender_session_id,
            "reply": reply,
        }
        try:
            data: dict[str, Any] = self._request(
                "POST",
                f"{_linked_path(server, session_id)}/messages",
                json=body,
                timeout=_LINKED_SEND_TIMEOUT_SECONDS,
            ).json()
        except WaypointError as exc:
            if not _may_have_arrived(exc):
                raise
            return {"send": "unknown"}
        return data

    # ── sessions ────────────────────────────────────────────────────────

    def list_sessions(
        self,
        spawned_by: str | None = None,
        tags: list[str] | None = None,
        recursive: bool = False,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if spawned_by is not None:
            params["spawned_by"] = spawned_by
        if tags:
            params["tag"] = list(tags)
        if recursive:
            params["recursive"] = "true"
        data: list[dict[str, Any]] = self._request(
            "GET", "/api/sessions", params=params if params else None
        ).json()["sessions"]
        return data

    def find_session(self, session_id: str) -> dict[str, Any] | None:
        """The session with this id, or ``None``.

        Asked for with ``?id=``, so typed text cannot reach another route. A
        backend that ignores ``id`` answers with every session, so the id is
        matched here too.
        """
        sessions: list[dict[str, Any]] = self._request(
            "GET", "/api/sessions", params={"id": session_id}
        ).json()["sessions"]
        return next((s for s in sessions if s["id"] == session_id), None)

    def set_session_tags(
        self,
        session_id: str,
        *,
        set_tags: dict[str, str] | None = None,
        unset: list[str] | None = None,
    ) -> dict[str, Any]:
        body = {"set": set_tags or {}, "unset": unset or []}
        data: dict[str, Any] = self._request(
            "PATCH", f"/api/sessions/{session_id}/tags", json=body
        ).json()["session"]
        return data

    def get_session(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", f"/api/sessions/{session_id}"
        ).json()["session"]
        return data

    async def stream_session_envelopes(
        self, session_id: str
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield decoded envelopes from the per-session WebSocket.

        The server pushes a ``session_state`` envelope on connect, then
        ``session_state`` and ``event`` envelopes as the session changes,
        until it closes the connection. Decoding only — callers decide which
        envelopes to act on (see ``session_status_from_envelope`` /
        ``is_event_envelope``).
        """
        url = websocket_url(
            str(self._client.base_url),
            f"/ws/sessions/{session_id}",
            token=self.token(),
        )
        async with ws_connect(url) as connection:
            async for message in connection:
                yield json.loads(message)

    def list_backends(self) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = self._request("GET", "/api/backends").json()[
            "backends"
        ]
        return data

    def get_me(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("GET", "/api/me").json()
        return data

    def get_notifications_status(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("GET", "/api/notifications/status").json()
        return data

    def list_models(
        self,
        backend: str,
        *,
        launch_target_id: str | None = None,
        include_hidden: bool = False,
        account_profile_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if launch_target_id is not None:
            params["launch_target_id"] = launch_target_id
        if include_hidden:
            params["include_hidden"] = include_hidden
        if account_profile_id is not None:
            params["account_profile_id"] = account_profile_id
        data: dict[str, Any] = self._request(
            "GET", f"/api/backends/{backend}/models", params=params or None
        ).json()
        return data

    def probe_account(
        self,
        backend: str,
        profile: str,
        *,
        launch_target_id: str | None = None,
        show_key: bool = False,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if launch_target_id is not None:
            params["launch_target_id"] = launch_target_id
        if show_key:
            params["show_key"] = show_key
        data: dict[str, Any] = self._request(
            "GET",
            f"/api/backends/{backend}/accounts/{profile}/probe",
            params=params or None,
        ).json()
        return data

    def account_doctor(
        self,
        backend: str,
        *,
        launch_target_id: str | None = None,
        show_paths: bool = False,
        show_key: bool = False,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if launch_target_id is not None:
            params["launch_target_id"] = launch_target_id
        if show_paths:
            params["show_paths"] = show_paths
        if show_key:
            params["show_key"] = show_key
        data: list[dict[str, Any]] = self._request(
            "GET", f"/api/backends/{backend}/accounts/doctor", params=params or None
        ).json()
        return data

    def setup_account_transcripts(
        self,
        backend: str,
        profile: str,
        *,
        launch_target_id: str | None = None,
        shared_dir: str | None = None,
        policy: str | None = None,
    ) -> dict[str, Any]:
        params = (
            {"launch_target_id": launch_target_id}
            if launch_target_id is not None
            else None
        )
        body: dict[str, Any] = {}
        if shared_dir is not None:
            body["shared_dir"] = shared_dir
        if policy is not None:
            body["policy"] = policy
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/backends/{backend}/accounts/{profile}/setup-transcripts",
            params=params,
            json=body,
        ).json()
        return data

    def list_threads(
        self,
        backend: str,
        *,
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if launch_target_id is not None:
            params["launch_target_id"] = launch_target_id
        if account_profile_id is not None:
            params["account_profile_id"] = account_profile_id
        data: list[dict[str, Any]] = self._request(
            "GET", f"/api/backends/{backend}/threads", params=params or None
        ).json()["threads"]
        return data

    def get_events(
        self,
        session_id: str,
        *,
        messages: int | None = None,
        before_sequence: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, int] = {}
        if messages is not None:
            params["messages"] = messages
        if before_sequence is not None:
            params["before_sequence"] = before_sequence
        data: dict[str, Any] = self._request(
            "GET", f"/api/sessions/{session_id}/events", params=params
        ).json()
        return data

    def create_session(
        self,
        *,
        backend: str | None = None,
        cwd: str | None = None,
        launch_target_id: str | None = None,
        launch_mode: str | None = None,
        transport: str | None = None,
        title: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        permission_mode: str | None = None,
        spawner_session_id: str | None = None,
        worktree: WorktreeRequest | None = None,
        args: list[str] | None = None,
        config_overrides: list[str] | None = None,
        tags: dict[str, str] | None = None,
        launch_env: dict[str, str] | None = None,
        account_profile_id: str | None = None,
        usage_limit_source: str | None = None,
        usage_provider_id: str | None = None,
        usage_provider_account_key: str | None = None,
        preset_id: str | None = None,
        use_default_preset: bool = False,
    ) -> dict[str, Any]:
        # Unset/empty fields are omitted, not sent as null: an omitted field is
        # left to the preset (or the server default), while a present value is
        # treated as an explicit override. Sending null would defeat preset merge.
        body: dict[str, Any] = {}
        for key, value in (
            ("backend", backend),
            ("cwd", cwd),
            ("launch_target_id", launch_target_id),
            ("title", title),
            ("model", model),
            ("effort", effort),
            ("permission_mode", permission_mode),
            ("spawner_session_id", spawner_session_id),
            ("worktree", worktree),
            ("launch_mode", launch_mode),
            ("transport", transport),
            ("account_profile_id", account_profile_id),
            ("usage_limit_source", usage_limit_source),
            ("usage_provider_id", usage_provider_id),
            ("usage_provider_account_key", usage_provider_account_key),
            ("preset_id", preset_id),
        ):
            if value is not None:
                body[key] = value
        if args:
            body["args"] = args
        if config_overrides:
            body["config_overrides"] = config_overrides
        if tags:
            body["tags"] = tags
        if launch_env is not None:
            body["launch_env"] = launch_env
        if use_default_preset:
            body["use_default_preset"] = True
        data: dict[str, Any] = self._request(
            "POST",
            "/api/sessions",
            json=body,
            timeout=(
                httpx.USE_CLIENT_DEFAULT
                if worktree is None
                else _WORKTREE_LAUNCH_TIMEOUT_SECONDS
            ),
        ).json()["session"]
        return data

    def attach_tmux(
        self,
        tmux_target: str,
        *,
        backend_hint: str | None = None,
        title: str | None = None,
        spawner_session_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"tmux_target": tmux_target}
        for key, value in (
            ("backend_hint", backend_hint),
            ("title", title),
            ("spawner_session_id", spawner_session_id),
        ):
            if value is not None:
                body[key] = value
        data: dict[str, Any] = self._request(
            "POST", "/api/sessions/attach-tmux", json=body
        ).json()["session"]
        return data

    def import_thread(self, backend: str, body: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/backends/{backend}/sessions/import", json=body
        ).json()["session"]
        return data

    def post_files(
        self, session_id: str, paths: list[Path], caption: str | None
    ) -> dict[str, Any]:
        """Post ``paths`` into the session's conversation, in this order."""
        with ExitStack() as opened:
            data: dict[str, Any] = self._request(
                "POST",
                f"/api/sessions/{session_id}/posted-files",
                files=[
                    (
                        "files",
                        (_upload_name(path), opened.enter_context(path.open("rb"))),
                    )
                    for path in paths
                ],
                data={"caption": caption} if caption else None,
                timeout=_POST_FILES_TIMEOUT_SECONDS,
            ).json()
        return data

    def shell_session(self, backend: str, native_id: str) -> str | None:
        """The session of an agent's shell that names ``native_id``, or ``None``."""
        try:
            data: dict[str, Any] = self._request(
                "GET",
                f"/api/backends/{backend}/shell-sessions/{quote(native_id, safe='')}",
            ).json()
        except WaypointError as exc:
            if exc.status_code == httpx.codes.NOT_FOUND:
                return None
            raise
        return str(data["session_id"])

    def upload_attachment(
        self, session_id: str, path: Path, *, pin: bool = False
    ) -> dict[str, Any]:
        with path.open("rb") as handle:
            spec: dict[str, Any] = self._request(
                "POST",
                f"/api/sessions/{session_id}/attachments",
                files={"file": (_upload_name(path), handle)},
                data={"pin": "true"} if pin else None,
            ).json()
        return spec

    def list_attachments(self, session_id: str) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = self._request(
            "GET", f"/api/sessions/{session_id}/attachments"
        ).json()
        return data

    def download_attachment(
        self, session_id: str, attachment_id: str
    ) -> tuple[bytes, str]:
        """Fetch an attachment's bytes plus its original filename.

        The serve endpoint authenticates by ``?token=`` query param (it must be
        loadable from an ``<img>`` tag), not the Bearer header the other routes
        use, so the token rides in the query string here.
        """
        response = self._request(
            "GET",
            f"/api/sessions/{session_id}/attachments/{attachment_id}",
            query_token=True,
            # A file a browser could render as markup answers with its address
            # that holds no token.
            follow_redirects=True,
        )
        return response.content, _content_disposition_filename(response, attachment_id)

    def delete_attachment(self, session_id: str, attachment_id: str) -> None:
        self._request(
            "DELETE", f"/api/sessions/{session_id}/attachments/{attachment_id}"
        )

    def delete_all_attachments(self, session_id: str) -> None:
        self._request("DELETE", f"/api/sessions/{session_id}/attachments")

    def pin_attachment(self, session_id: str, attachment_id: str) -> None:
        self._request(
            "POST", f"/api/sessions/{session_id}/attachments/{attachment_id}/pin"
        )

    def unpin_attachment(self, session_id: str, attachment_id: str) -> None:
        self._request(
            "DELETE", f"/api/sessions/{session_id}/attachments/{attachment_id}/pin"
        )

    def send_input(
        self,
        session_id: str,
        text: str,
        *,
        submit: bool = True,
        attachments: list[str] | None = None,
        sender_session_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"text": text, "submit": submit}
        if attachments:
            body["attachments"] = attachments
        if sender_session_id:
            body["sender_session_id"] = sender_session_id
        try:
            payload = self._request(
                "POST",
                f"/api/sessions/{session_id}/input",
                json=body,
                timeout=_SEND_TIMEOUT_SECONDS,
            ).json()
            return _delivered_or_held(payload)
        except WaypointError as exc:
            if not isinstance(exc.__cause__, httpx.TimeoutException):
                raise
        return self._after_send_timeout(session_id, running_means_delivered=True)

    def _after_send_timeout(
        self, session_id: str, *, running_means_delivered: bool
    ) -> dict[str, Any]:
        """The server may have accepted a send that timed out: report the session
        as it is now."""
        try:
            session = self.get_session(session_id)
        except WaypointError:
            return {"id": session_id, "send": "unknown"}
        running = running_means_delivered and session.get("status") == "running"
        return {**session, "send": "delivered" if running else "unknown"}

    def run_shell(
        self,
        session_id: str,
        command: str,
        *,
        sender_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a shell command in the session, for the human or, with a sender,
        for that session, whose command a held target queues as its messages."""
        body: dict[str, Any] = {"command": command}
        if sender_session_id:
            body["sender_session_id"] = sender_session_id
        try:
            payload = self._request(
                "POST",
                f"/api/sessions/{session_id}/shell",
                json=body,
                timeout=_SEND_TIMEOUT_SECONDS,
            ).json()
            return _delivered_or_held(payload)
        except WaypointError as exc:
            if not isinstance(exc.__cause__, httpx.TimeoutException):
                raise
        # A running session does not say the command was taken, as a turn does.
        return self._after_send_timeout(session_id, running_means_delivered=False)

    def answer_question(
        self,
        session_id: str,
        answer: str,
        *,
        tool_use_id: str | None = None,
        answers: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        body = {
            "answer": answer,
            "tool_use_id": tool_use_id,
            "answers": answers,
        }
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/answer-question",
            json=body,
            timeout=_SEND_TIMEOUT_SECONDS,
        ).json()["session"]
        return data

    def cancel_question(
        self, session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/cancel-question",
            json={"tool_use_id": tool_use_id},
        ).json()["session"]
        return data

    def approve_plan(
        self,
        session_id: str,
        plan_item_id: str,
        decision: str = "accept",
        *,
        text: str | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/approve-plan",
            json={"plan_item_id": plan_item_id, "decision": decision, "text": text},
        ).json()["session"]
        return data

    def get_fork_options(self, session_id: str) -> dict[str, Any]:
        """Where a fork of the session can start and end."""
        data: dict[str, Any] = self._request(
            "GET", f"/api/sessions/{session_id}/fork-options"
        ).json()
        return data

    def fork_session(
        self,
        session_id: str,
        *,
        spawner_session_id: str | None = None,
        title: str | None = None,
        tags: dict[str, str] | None = None,
        start: dict[str, Any] | None = None,
        end: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``start`` and ``end`` say which part of the conversation the fork
        keeps; without them it keeps all of it."""
        points = {
            name: point
            for name, point in (("start", start), ("end", end))
            if point is not None
        }
        return self._derive_session(
            session_id, "fork", spawner_session_id, title, tags, points
        )

    def clone_session(
        self,
        session_id: str,
        *,
        spawner_session_id: str | None = None,
        title: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return self._derive_session(
            session_id, "clone", spawner_session_id, title, tags
        )

    def _derive_session(
        self,
        session_id: str,
        action: str,
        spawner_session_id: str | None,
        title: str | None,
        tags: dict[str, str] | None,
        points: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = dict(points or {})
        if spawner_session_id:
            body["spawner_session_id"] = spawner_session_id
        if title is not None:
            body["title"] = title
        if tags:
            body["tags"] = tags
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/{action}",
            json=body,
            # A fork of part of a conversation reads it first, and one from a
            # new summary sends the agent a message.
            timeout=_SEND_TIMEOUT_SECONDS,
        ).json()["session"]
        return data

    def reattach(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/sessions/{session_id}/reattach"
        ).json()["session"]
        return data

    def resume(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/sessions/{session_id}/resume"
        ).json()["session"]
        return data

    def list_history(
        self,
        query: str = "",
        *,
        cursor: str | None = None,
        limit: int = 20,
        exclude_sources: list[str] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"q": query, "limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        if exclude_sources:
            params["exclude_source"] = exclude_sources
        data: dict[str, Any] = self._request(
            "GET", "/api/sessions/history", params=params
        ).json()
        return data

    def list_held_messages(self, session_id: str) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = self._request(
            "GET", f"/api/sessions/{session_id}/held-messages"
        ).json()["held_messages"]
        return data

    def release_held_message(self, held_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/held-messages/{held_id}/release",
            timeout=_SEND_TIMEOUT_SECONDS,
        ).json()["session"]
        return data

    def release_held_messages(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/held-messages/release",
            timeout=_SEND_TIMEOUT_SECONDS,
        ).json()["session"]
        return data

    def cancel_held_message(self, held_id: str) -> None:
        self._request("DELETE", f"/api/held-messages/{held_id}")

    def cancel_held_messages(self, session_id: str) -> None:
        self._request("DELETE", f"/api/sessions/{session_id}/held-messages")

    def set_permission_mode(self, session_id: str, mode: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/mode",
            json={"mode": mode},
        ).json()["session"]
        return data

    def set_title(self, session_id: str, title: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "PATCH",
            f"/api/sessions/{session_id}/title",
            json={"title": title},
        ).json()["session"]
        return data

    def set_model(
        self,
        session_id: str,
        model: str | None,
        *,
        allow_restart: bool = True,
    ) -> dict[str, Any]:
        # ``model: null`` clears an explicit override back to the launch default.
        body: dict[str, Any] = {"model": model}
        # A server that predates the field ignores it and restarts.
        if not allow_restart:
            body["allow_restart"] = False
        data: dict[str, Any] = self._request(
            "POST", f"/api/sessions/{session_id}/model", json=body
        ).json()["session"]
        return data

    def set_effort(self, session_id: str, effort: str | None) -> dict[str, Any]:
        # ``effort: null`` clears an explicit override back to the launch default.
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/effort",
            json={"effort": effort},
        ).json()["session"]
        return data

    def get_launch_settings(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", f"/api/sessions/{session_id}/launch-settings"
        ).json()
        return data

    def update_launch_settings(
        self,
        session_id: str,
        *,
        transport: str | None = _UNSET,
        account_profile_id: str | None = _UNSET,
        args: list[str] | None = None,
        config_overrides: list[str] | None = None,
        env_set: dict[str, str] | None = None,
        env_unset: list[str] | None = None,
        usage_limit_source: str | None = None,
        usage_provider_id: str | None = None,
        usage_provider_account_key: str | None = None,
        restart: bool = False,
    ) -> dict[str, Any]:
        # Omitted fields are left unchanged server-side; only send the fields the
        # caller set so the PATCH is a true partial update. ``transport`` and
        # ``account_profile_id`` default to ``_UNSET`` so an explicit ``None``
        # serialises as JSON ``null`` (clear the profile / no-op transport),
        # distinct from omission — the runtime keys that off ``model_fields_set``.
        body: dict[str, Any] = {"restart": restart}
        if transport is not _UNSET:
            body["transport"] = transport
        if account_profile_id is not _UNSET:
            body["account_profile_id"] = account_profile_id
        if args is not None:
            body["args"] = args
        if config_overrides is not None:
            body["config_overrides"] = config_overrides
        if env_set:
            body["env_set"] = env_set
        if env_unset:
            body["env_unset"] = env_unset
        for key, value in (
            ("usage_limit_source", usage_limit_source),
            ("usage_provider_id", usage_provider_id),
            ("usage_provider_account_key", usage_provider_account_key),
        ):
            if value is not None:
                body[key] = value
        data: dict[str, Any] = self._request(
            "PATCH", f"/api/sessions/{session_id}/launch-settings", json=body
        ).json()["session"]
        return data

    def interrupt(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/sessions/{session_id}/interrupt"
        ).json()["session"]
        return data

    def terminate(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/sessions/{session_id}/terminate"
        ).json()["session"]
        return data

    def delete(
        self,
        session_id: str,
        *,
        force: bool = False,
        prune_branches: bool = False,
        actor_session_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if force:
            params["force"] = force
        if prune_branches:
            params["prune_branches"] = prune_branches
        if actor_session_id:
            params["actor_session_id"] = actor_session_id
        data: dict[str, Any] = self._request(
            "DELETE",
            f"/api/sessions/{session_id}",
            params=params or None,
        ).json()
        return data

    def approve(
        self,
        session_id: str,
        decision: str,
        *,
        text: str | None = None,
        approval_id: str | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/approve",
            json={"decision": decision, "text": text, "approval_id": approval_id},
        ).json()["session"]
        return data

    # ── board ───────────────────────────────────────────────────────────

    def list_board_channels(self) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = self._request("GET", "/api/board").json()[
            "channels"
        ]
        return data

    def read_board(
        self, channel: str, *, since: int | None = None, key: str | None = None
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if since is not None:
            params["since"] = since
        if key is not None:
            params["key"] = key
        data: list[dict[str, Any]] = self._request(
            "GET", f"/api/board/{channel}", params=params or None
        ).json()["entries"]
        return data

    def post_board(
        self,
        channel: str,
        text: str,
        *,
        key: str | None = None,
        author_session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = {
            "text": text,
            "key": key,
            "author_session_id": author_session_id,
            "metadata": metadata or {},
        }
        data: dict[str, Any] = self._request(
            "POST", f"/api/board/{channel}", json=body
        ).json()["entry"]
        return data

    def clear_board(
        self,
        channel: str,
        keep_last: int | None = None,
        *,
        actor_session_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if keep_last is not None:
            params["keep_last"] = keep_last
        if actor_session_id:
            params["actor_session_id"] = actor_session_id
        data: dict[str, Any] = self._request(
            "POST", f"/api/board/{channel}/clear", params=params or None
        ).json()
        return data

    def delete_board(
        self, channel: str, *, actor_session_id: str | None = None
    ) -> dict[str, Any]:
        params = {"actor_session_id": actor_session_id} if actor_session_id else None
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/board/{channel}", params=params
        ).json()
        return data

    def delete_board_entry(
        self, channel: str, entry_id: int, *, actor_session_id: str | None = None
    ) -> dict[str, Any]:
        params = {"actor_session_id": actor_session_id} if actor_session_id else None
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/board/{channel}/entries/{entry_id}", params=params
        ).json()
        return data

    def update_board_entry(
        self,
        channel: str,
        entry_id: int,
        text: str | None = None,
        metadata: dict[str, Any] | None = None,
        merge: bool = False,
        unset: list[str] | None = None,
        author_session_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"metadata": metadata or {}}
        if text is not None:
            body["text"] = text
        if merge:
            body["merge"] = True
        if unset:
            body["unset"] = list(unset)
        if author_session_id is not None:
            body["author_session_id"] = author_session_id
        data: dict[str, Any] = self._request(
            "PATCH", f"/api/board/{channel}/entries/{entry_id}", json=body
        ).json()["entry"]
        return data

    # ── inbox ─────────────────────────────────────────────────────────

    def post_inbox(
        self,
        subject: str,
        blocks: list[dict[str, Any]],
        *,
        from_session_id: str | None = None,
    ) -> dict[str, Any]:
        body = {
            "subject": subject,
            "blocks": blocks,
            "from_session_id": from_session_id,
        }
        data: dict[str, Any] = self._request("POST", "/api/inbox", json=body).json()[
            "item"
        ]
        return data

    def get_inbox(self, item_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request("GET", f"/api/inbox/{item_id}").json()[
            "item"
        ]
        return data

    def list_inbox(
        self,
        *,
        status: str | None = None,
        query: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if status is not None:
            params["status"] = status
        if query is not None:
            params["q"] = query
        if limit is not None:
            params["limit"] = limit
        if cursor is not None:
            params["cursor"] = cursor
        data: dict[str, Any] = self._request(
            "GET", "/api/inbox", params=params or None
        ).json()
        return data

    def submit_inbox_block(
        self,
        item_id: str,
        block_id: str,
        *,
        answer: dict[str, Any] | None = None,
        reply: dict[str, Any] | None = None,
        actor_session_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "answer": answer,
            "reply": reply,
            "actor_session_id": actor_session_id,
        }
        data: dict[str, Any] = self._request(
            "POST", f"/api/inbox/{item_id}/blocks/{block_id}", json=body
        ).json()["item"]
        return data

    def mark_inbox_read(
        self, item_id: str, *, actor_session_id: str | None = None
    ) -> dict[str, Any]:
        params = (
            {"actor_session_id": actor_session_id}
            if actor_session_id is not None
            else None
        )
        data: dict[str, Any] = self._request(
            "POST", f"/api/inbox/{item_id}/read", params=params
        ).json()["item"]
        return data

    def delete_inbox(self, item_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request("DELETE", f"/api/inbox/{item_id}").json()
        return data

    def unresolved_inbox_count(self) -> int:
        data: dict[str, Any] = self._request(
            "GET", "/api/inbox/unresolved-count"
        ).json()
        return int(data["unresolved_count"])

    async def stream_inbox_envelopes(
        self, item_id: str
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield decoded envelopes from the per-item inbox WebSocket.

        The server pushes an ``inbox_update`` envelope on connect (the full
        item, or a terminal ``deleted`` frame if the item is already gone),
        then one ``inbox_update`` per change until it closes.
        """
        url = websocket_url(
            str(self._client.base_url),
            f"/ws/inbox/{item_id}",
            token=self.token(),
        )
        async with ws_connect(url) as connection:
            async for message in connection:
                yield json.loads(message)

    async def stream_global_envelopes(self) -> AsyncIterator[dict[str, Any]]:
        """Yield decoded envelopes from the global ``/ws/sessions`` WebSocket.

        Carries ``session_list_update``/``session_state`` frames plus the
        content-free ``board_update`` frame (payload ``{"channel": ...}``, or
        ``{"channel": null}`` for a broad change). Decoding only; callers filter.
        """
        url = websocket_url(
            str(self._client.base_url), "/ws/sessions", token=self.token()
        )
        async with ws_connect(url) as connection:
            async for message in connection:
                yield json.loads(message)

    # ── wake subscriptions ────────────────────────────────────────────────

    def register_wake(self, session_id: str, body: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/sessions/{session_id}/wake-subscriptions", json=body
        ).json()["subscription"]
        return data

    def list_wakes(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", f"/api/sessions/{session_id}/wake-subscriptions"
        ).json()
        return data

    def unregister_wake(self, session_id: str, sub_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/sessions/{session_id}/wake-subscriptions/{sub_id}"
        ).json()
        return data

    # ── context watches ─────────────────────────────────────────────────

    def start_context_watch(
        self, session_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/sessions/{session_id}/context-watch", json=body
        ).json()
        return data

    def get_context_watch(self, session_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", f"/api/sessions/{session_id}/context-watch"
        ).json()
        return data

    def update_context_watch(
        self, session_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "PATCH", f"/api/sessions/{session_id}/context-watch", json=body
        ).json()
        return data

    def stop_context_watch(self, session_id: str) -> None:
        self._request("DELETE", f"/api/sessions/{session_id}/context-watch")

    def set_context_watch_phase(
        self, session_id: str, phase: str, grounding: str | None = None
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "PUT",
            f"/api/sessions/{session_id}/context-watch/phase",
            json={"phase": phase, "grounding": grounding},
        ).json()
        return data

    def compact_context_watch(
        self,
        session_id: str,
        grounding: str,
        *,
        grounding_only: bool = False,
        own_turn: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/context-watch/compact",
            json={
                "grounding": grounding,
                "grounding_only": grounding_only,
                "own_turn": own_turn,
                "force": force,
            },
            timeout=_COMPACT_TIMEOUT_SECONDS,
        ).json()
        return data

    def park_context_watch(
        self, session_id: str, level: str, *, force: bool = False
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/context-watch/park",
            json={"level": level, "force": force},
            timeout=_SEND_TIMEOUT_SECONDS + 30,
        ).json()
        return data

    def list_context_watches(self, lead: str | None = None) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = self._request(
            "GET", "/api/context-watches", params={"lead": lead} if lead else None
        ).json()["watches"]
        return data

    # ── schedules ───────────────────────────────────────────────────────

    def list_schedules(self) -> dict[str, Any]:
        """The scheduled sessions and the scheduler's state."""
        data: dict[str, Any] = self._request("GET", "/api/schedules").json()
        return data

    def hold_scheduler(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("POST", "/api/scheduler/hold").json()
        return data

    def resume_scheduler(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("POST", "/api/scheduler/resume").json()
        return data

    def create_schedule(
        self,
        *,
        backend: str | None = None,
        cwd: str | None = None,
        launch_target_id: str | None = None,
        launch_mode: str | None = None,
        transport: str | None = None,
        title: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        permission_mode: str | None = None,
        initial_prompt: str | None = None,
        args: list[str] | None = None,
        config_overrides: list[str] | None = None,
        delay_seconds: int | None = None,
        scheduled_at: str | None = None,
        cron: str | None = None,
        timezone: str | None = None,
        start_at: str | None = None,
        launch_env: dict[str, str] | None = None,
        account_profile_id: str | None = None,
        usage_limit_source: str | None = None,
        usage_provider_id: str | None = None,
        usage_provider_account_key: str | None = None,
        preset_id: str | None = None,
        use_default_preset: bool = False,
    ) -> dict[str, Any]:
        # Omit unset/empty optionals so a preset (or the server's model defaults)
        # applies; a present value is an explicit override. Sending an explicit
        # null for a non-optional-with-default field like launch_mode is a 422.
        body: dict[str, Any] = {}
        optional = {
            "backend": backend,
            "cwd": cwd,
            "launch_target_id": launch_target_id,
            "launch_mode": launch_mode,
            "transport": transport,
            "title": title,
            "model": model,
            "effort": effort,
            "permission_mode": permission_mode,
            "initial_prompt": initial_prompt,
            "delay_seconds": delay_seconds,
            "scheduled_at": scheduled_at,
            "cron": cron,
            "timezone": timezone,
            "start_at": start_at,
            "launch_env": launch_env,
            "account_profile_id": account_profile_id,
            "usage_limit_source": usage_limit_source,
            "usage_provider_id": usage_provider_id,
            "usage_provider_account_key": usage_provider_account_key,
            "preset_id": preset_id,
        }
        body.update(
            {key: value for key, value in optional.items() if value is not None}
        )
        if args:
            body["args"] = args
        if config_overrides:
            body["config_overrides"] = config_overrides
        if use_default_preset:
            body["use_default_preset"] = True
        data: dict[str, Any] = self._request(
            "POST", "/api/schedules", json=body
        ).json()["schedule"]
        return data

    def delete_schedule(self, schedule_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/schedules/{schedule_id}"
        ).json()["schedule"]
        return data

    def clear_schedule_history(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", "/api/schedules/clear-history"
        ).json()
        return data

    # ── session presets ──────────────────────────────────────────────────

    def list_session_presets(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("GET", "/api/session-presets").json()
        return data

    def get_session_preset(
        self, preset_id: str, *, include_secret_values: bool = False
    ) -> dict[str, Any]:
        params = {"include_secret_values": "true"} if include_secret_values else None
        data: dict[str, Any] = self._request(
            "GET", f"/api/session-presets/{preset_id}", params=params
        ).json()["preset"]
        return data

    def create_session_preset(self, body: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", "/api/session-presets", json=body
        ).json()["preset"]
        return data

    def update_session_preset(
        self, preset_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "PATCH", f"/api/session-presets/{preset_id}", json=body
        ).json()["preset"]
        return data

    def delete_session_preset(self, preset_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/session-presets/{preset_id}"
        ).json()
        return data

    def set_default_session_preset(self, preset_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/session-presets/{preset_id}/default"
        ).json()["preset"]
        return data

    def clear_default_session_preset(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "DELETE", "/api/session-presets/default"
        ).json()
        return data

    # ── manager state machine ────────────────────────────────────────────

    def manager_list(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("GET", "/api/manager").json()
        return data

    def manager_init(self, config: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", "/api/manager/init", json={"config": config}
        ).json()["config"]
        return data

    def manager_state(self, manager_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", f"/api/manager/{manager_id}/state"
        ).json()
        return data

    def manager_next(
        self, manager_id: str, tried: list[str] | None = None
    ) -> dict[str, Any]:
        params = {"tried": tried} if tried else None
        data: dict[str, Any] = self._request(
            "GET", f"/api/manager/{manager_id}/next", params=params
        ).json()
        return data

    def manager_reconcile(self, manager_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", f"/api/manager/{manager_id}/reconcile"
        ).json()
        return data

    def manager_create_ticket(
        self, manager_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST", f"/api/manager/{manager_id}/tickets", json=body
        ).json()["ticket"]
        return data

    def manager_get_ticket(self, manager_id: str, ticket_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", f"/api/manager/{manager_id}/tickets/{ticket_id}"
        ).json()["ticket"]
        return data

    def manager_deinit(self, manager_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/manager/{manager_id}"
        ).json()
        return data

    def manager_delete_ticket(self, manager_id: str, ticket_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/manager/{manager_id}/tickets/{ticket_id}"
        ).json()
        return data

    def manager_update_ticket(
        self, manager_id: str, ticket_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "PATCH", f"/api/manager/{manager_id}/tickets/{ticket_id}", json=body
        ).json()["ticket"]
        return data

    def manager_transition_ticket(
        self, manager_id: str, ticket_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/manager/{manager_id}/tickets/{ticket_id}/transition",
            json=body,
        ).json()["ticket"]
        return data

    # ── message schedules ────────────────────────────────────────────────

    def list_message_schedules(self, session_id: str | None = None) -> dict[str, Any]:
        """The scheduled messages and the scheduler's state."""
        params: dict[str, str] = {}
        if session_id is not None:
            params["session_id"] = session_id
        data: dict[str, Any] = self._request(
            "GET", "/api/message-schedules", params=params if params else None
        ).json()
        return data

    def create_message_schedule(
        self,
        session_id: str,
        text: str,
        *,
        submit: bool = True,
        delay_seconds: int | None = None,
        scheduled_at: str | None = None,
        cron: str | None = None,
        timezone: str | None = None,
        start_at: str | None = None,
        attachments: list[str] | None = None,
        trigger: str | None = None,
        idle_batch_mode: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"text": text, "submit": submit}
        if delay_seconds is not None:
            body["delay_seconds"] = delay_seconds
        if scheduled_at is not None:
            body["scheduled_at"] = scheduled_at
        if cron is not None:
            body["cron"] = cron
        if timezone is not None:
            body["timezone"] = timezone
        if start_at is not None:
            body["start_at"] = start_at
        if attachments:
            body["attachments"] = attachments
        if trigger is not None:
            body["trigger"] = trigger
        if idle_batch_mode is not None:
            body["idle_batch_mode"] = idle_batch_mode
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/sessions/{session_id}/message-schedules",
            json=body,
        ).json()["message_schedule"]
        return data

    def delete_message_schedule(self, schedule_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "DELETE", f"/api/message-schedules/{schedule_id}"
        ).json()["message_schedule"]
        return data

    def send_message_schedule_now(self, schedule_id: str) -> dict[str, Any]:
        """Returns ``message_schedule`` and ``held``, true when the session held
        the message (Focus, a dialog, a restore, other text in its input)."""
        data: dict[str, Any] = self._request(
            "POST",
            f"/api/message-schedules/{schedule_id}/send-now",
            timeout=_SEND_TIMEOUT_SECONDS,
        ).json()
        return data

    def clear_message_schedule_history(
        self, session_id: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if session_id is not None:
            params["session_id"] = session_id
        data: dict[str, Any] = self._request(
            "POST", "/api/message-schedules/clear-history", params=params or None
        ).json()
        return data

    # ── usage ────────────────────────────────────────────────────────────

    def get_usage(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("GET", "/api/usage").json()
        return data

    def refresh_usage(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request("POST", "/api/usage/refresh").json()
        return data

    def get_usage_provider_options(self) -> dict[str, Any]:
        data: dict[str, Any] = self._request(
            "GET", "/api/usage-provider-options"
        ).json()
        return data

    def set_usage_limit_source(
        self,
        session_id: str,
        *,
        usage_limit_source: str = "plugin",
        usage_provider_id: str | None = None,
        usage_provider_account_key: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"usage_limit_source": usage_limit_source}
        if usage_provider_id is not None:
            body["usage_provider_id"] = usage_provider_id
        if usage_provider_account_key is not None:
            body["usage_provider_account_key"] = usage_provider_account_key
        data: dict[str, Any] = self._request(
            "PATCH", f"/api/sessions/{session_id}/usage-limit-source", json=body
        ).json()["session"]
        return data

    # ── telemetry ───────────────────────────────────────────────────────

    def get_telemetry_overview(
        self,
        *,
        preset: str | None = None,
        start: str | None = None,
        end: str | None = None,
        backends: list[str] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if preset is not None:
            params["preset"] = preset
        if start is not None:
            params["start"] = start
        if end is not None:
            params["end"] = end
        if backends:
            params["backend"] = list(backends)
        data: dict[str, Any] = self._request(
            "GET", "/api/telemetry/overview", params=params or None
        ).json()
        return data
