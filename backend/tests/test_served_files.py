"""The files the API serves from its own origin, and the keys that open a page."""

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from starlette.testclient import TestClient

from waypoint.api import create_app
from waypoint.client import WaypointClient
from waypoint.log_redaction import RedactCredentials
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus
from waypoint.served_files import (
    FileKeys,
    KeyCheck,
    served_file_headers,
)
from waypoint.settings import Settings

PAGE = b"<script>fetch(location.href)</script>"


def _app(tmp_path: Path) -> tuple[Any, str]:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    context = app.state.context
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "page.html").write_bytes(PAGE)
    now = datetime.now(UTC)
    context.storage.create_session(
        SessionRecord(
            id="s1",
            backend="claude_code",
            source=SessionSource.MANAGED,
            title="t",
            cwd=str(workspace),
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(tmp_path / "raw.log"),
            structured_log_path=str(tmp_path / "events.jsonl"),
        )
    )
    return app, context.tokens.issue().token


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def _save(app: Any, name: str, mime: str) -> str:
    spec = app.state.context.runtime.attachments.save(
        "s1", data=PAGE, filename=name, content_type=mime
    )
    return spec.id


def _addresses(app: Any) -> dict[str, str]:
    return {
        "attachment": f"/api/sessions/s1/attachments/{_save(app, 'p.html', 'text/html')}?",
        "workspace": "/api/sessions/s1/workspace/file?path=page.html&raw=1&",
    }


def _key_of(location: str) -> str:
    return parse_qs(urlsplit(location).query)["key"][0]


@pytest.mark.parametrize("route", ["attachment", "workspace"])
async def test_a_page_is_served_at_an_address_without_the_token(
    tmp_path: Path, route: str
) -> None:
    app, token = _app(tmp_path)
    address = _addresses(app)[route]

    async with _client(app) as client:
        sent_on = await client.get(f"{address}token={token}")
        location = sent_on.headers["location"]
        page = await client.get(str(sent_on.url.join(location)))

    assert sent_on.status_code == 303
    assert token not in location and sent_on.content == b""
    assert sent_on.headers["cache-control"] == "no-store"
    assert sent_on.headers["referrer-policy"] == "no-referrer"
    assert page.status_code == 200 and page.content == PAGE
    policy = page.headers["content-security-policy"].split()
    assert policy[:2] == ["sandbox", "allow-scripts"]
    assert "allow-same-origin" not in policy and "allow-top-navigation" not in policy
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["x-content-type-options"] == "nosniff"


async def test_a_key_opens_only_its_own_file(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    addresses = _addresses(app)
    other = _save(app, "q.html", "text/html")

    async with _client(app) as client:
        sent_on = await client.get(f"{addresses['attachment']}token={token}")
        key = _key_of(sent_on.headers["location"])
        refused = {
            "another attachment": await client.get(
                f"/api/sessions/s1/attachments/{other}?key={key}"
            ),
            "a workspace file": await client.get(f"{addresses['workspace']}key={key}"),
            "as the token": await client.get(f"{addresses['attachment']}token={key}"),
            "as a bearer token": await client.get(
                "/api/sessions", headers={"Authorization": f"Bearer {key}"}
            ),
            "the JSON read": await client.get(
                f"/api/sessions/s1/workspace/file?path=page.html&key={key}"
            ),
        }

    assert {name: response.status_code for name, response in refused.items()} == {
        "another attachment": 403,
        "a workspace file": 403,
        "as the token": 401,
        "as a bearer token": 401,
        "the JSON read": 401,
    }


async def test_a_workspace_page_s_key_opens_no_other_page(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    (tmp_path / "ws" / "other.html").write_bytes(PAGE)
    route = "/api/sessions/s1/workspace/file?raw=1&path="

    async with _client(app) as client:
        sent_on = await client.get(f"{route}page.html&token={token}")
        key = _key_of(sent_on.headers["location"])
        refused = await client.get(f"{route}other.html&key={key}")

    assert refused.status_code == 403


async def test_an_expired_or_altered_key_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = _app(tmp_path)
    address = _addresses(app)["attachment"]
    attachment_id = address.split("/")[-1].rstrip("?")
    secret_path = tmp_path / "data" / "file-key"
    with monkeypatch.context() as past:
        past.setattr("waypoint.served_files.KEY_LIFETIME_SECONDS", -1)
        expired = FileKeys(secret_path.read_bytes()).issue(
            "attachment", "s1", attachment_id
        )
    stamp, _, signature = expired.partition(".")
    altered = f"{int(stamp) + 3600}.{signature}"

    async with _client(app) as client:
        gone = await client.get(f"{address}key={expired}")
        forged = await client.get(f"{address}key={altered}")

    assert gone.status_code == 410 and "expired" in gone.text
    assert forged.status_code == 403 and "not valid" in forged.text


def test_keys_outlive_a_restart_and_depend_on_the_secret(tmp_path: Path) -> None:
    first = FileKeys.load(tmp_path / "file-key")
    key = first.issue("attachment", "s1", "a")

    assert FileKeys.load(tmp_path / "file-key").check(key, "attachment", "s1", "a") is (
        KeyCheck.VALID
    )
    assert FileKeys(b"x" * 32).check(key, "attachment", "s1", "a") is KeyCheck.INVALID
    assert (tmp_path / "file-key").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "key", ["", "nonsense", "1.", ".abc", "²³.abc", "-1.abc", "9" * 5000 + ".abc"]
)
def test_a_malformed_key_is_refused(key: str) -> None:
    assert FileKeys(b"x" * 32).check(key, "a") is KeyCheck.INVALID


async def test_an_uploaded_file_cannot_act_as_a_page(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    attachment_id = _save(app, "feed", "application/rss+xml")

    async with _client(app) as client:
        response = await client.get(
            f"/api/sessions/s1/attachments/{attachment_id}?token={token}"
        )

    assert response.headers["content-security-policy"] == "sandbox"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_only_an_exact_pdf_type_is_left_unsandboxed() -> None:
    assert "Content-Security-Policy" not in served_file_headers("application/pdf")
    for mime in (
        "application/pdf, text/html",
        "application/pdf; a=b",
        "text/html",
        "text/xml",
        "application/rss+xml",
        "multipart/x-mixed-replace; boundary=x",
        "application/octet-stream",
    ):
        assert served_file_headers(mime)["Content-Security-Policy"] == "sandbox", mime


def test_audio_and_video_keep_their_origin_so_a_browser_can_play_them() -> None:
    for mime in ("video/webm", "audio/mpeg", "Video/MP4", "audio/webm;codecs=opus"):
        assert served_file_headers(mime)["Content-Security-Policy"] == (
            "sandbox allow-same-origin"
        ), mime
    for mime in ("video/x+xml", "video/webm, text/html", "video/webm;a=1, text/html"):
        assert served_file_headers(mime)["Content-Security-Policy"] == "sandbox", mime


def test_logged_addresses_carry_no_credential() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/x?path=a.html&raw=1&key=9.abc&token=secret", "1.1", 200),
        None,
    )

    assert RedactCredentials().filter(record)
    assert record.getMessage() == (
        '1.2.3.4:5 - "GET /x?path=a.html&raw=1&key=...&token=... HTTP/1.1" 200'
    )


def test_the_cli_downloads_a_page(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    attachment_id = _save(app, "p.html", "text/html")
    client = WaypointClient(
        app.state.context.settings,
        token=token,
        # The CLI's own client follows no redirect unless asked to.
        client=TestClient(app, follow_redirects=False),
    )

    content, filename = client.download_attachment("s1", attachment_id)

    assert content == PAGE and filename == "p.html"
