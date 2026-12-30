"""The files the API serves from its own origin, and the keys that open one."""

import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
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
    KEY_LIFETIME_SECONDS,
    FileKeys,
    KeyCheck,
    served_file_headers,
    stays_at_token_address,
)
from waypoint.settings import Settings
from waypoint.workspace_fs import LocalWorkspaceFilesystem, RawFile

PAGE = b"<script>fetch(location.href)</script>"


def _app(tmp_path: Path, **settings: Any) -> tuple[Any, str]:
    app = create_app(Settings(data_dir=tmp_path / "data", **settings))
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


_WRITING_THE_SECRET = """
import fcntl, sys, time
with open(sys.argv[1], "wb") as handle:
    fcntl.flock(handle, fcntl.LOCK_EX)
    print("locked", flush=True)
    time.sleep(0.5)
    handle.write(b"o" * 32)
"""


def test_a_secret_another_process_is_writing_is_the_one_signed_with(
    tmp_path: Path,
) -> None:
    path = tmp_path / "file-key"
    command = [sys.executable, "-c", _WRITING_THE_SECRET, str(path)]

    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as writer:
        assert writer.stdout is not None
        assert writer.stdout.readline() == "locked\n"
        key = FileKeys.load(path).issue("a")

    assert writer.returncode == 0
    assert FileKeys(b"o" * 32).check(key, "a") is KeyCheck.VALID


def test_a_key_file_linked_to_no_file_is_made_where_it_points(tmp_path: Path) -> None:
    (tmp_path / "file-key").symlink_to(tmp_path / "elsewhere")

    key = FileKeys.load(tmp_path / "file-key").issue("a")

    held = (tmp_path / "elsewhere").read_bytes()
    assert FileKeys(held).check(key, "a") is KeyCheck.VALID


def test_a_key_file_linked_into_no_folder_fails_at_once(tmp_path: Path) -> None:
    (tmp_path / "file-key").symlink_to(tmp_path / "gone" / "key")

    with pytest.raises(FileNotFoundError):
        FileKeys.load(tmp_path / "file-key")


def test_a_file_keeps_one_key_for_an_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = FileKeys(b"x" * 32)
    clock = [7200.0]
    monkeypatch.setattr(
        "waypoint.served_files.time", SimpleNamespace(time=lambda: clock[0])
    )

    first = keys.issue("a")
    clock[0] = 10799.0

    assert keys.issue("a") == first
    # Never past the lifetime, and at most an hour short of it.
    assert int(first.split(".")[0]) - clock[0] == KEY_LIFETIME_SECONDS - 3599
    clock[0] = 10800.0
    assert keys.issue("a") != first


@pytest.mark.parametrize("held", [b"", b"short"])
def test_a_secret_cut_short_is_replaced_by_a_private_one(
    tmp_path: Path, held: bytes
) -> None:
    path = tmp_path / "file-key"
    path.write_bytes(held)
    path.chmod(0o644)

    keys = FileKeys.load(path)

    assert path.stat().st_mode & 0o777 == 0o600
    assert FileKeys(path.read_bytes()).check(keys.issue("a"), "a") is KeyCheck.VALID


@pytest.mark.parametrize(
    "key", ["", "nonsense", "1.", ".abc", "²³.abc", "-1.abc", "9" * 5000 + ".abc"]
)
def test_a_malformed_key_is_refused(key: str) -> None:
    assert FileKeys(b"x" * 32).check(key, "a") is KeyCheck.INVALID


async def _follow(app: Any, address: str) -> tuple[httpx.Response, httpx.Response]:
    """The answers at ``address`` and at the address it sends its reader on to."""
    async with _client(app) as client:
        first = await client.get(address)
        if first.status_code != 303:
            return first, first
        return first, await client.get(str(first.url.join(first.headers["location"])))


def _assert_left_the_token_address(
    token: str, sent_on: httpx.Response, served: httpx.Response
) -> None:
    assert sent_on.status_code == 303
    assert token not in sent_on.headers["location"]
    assert sent_on.headers["referrer-policy"] == "no-referrer"
    assert served.status_code == 200 and served.content == PAGE
    assert served.headers["content-security-policy"] == "sandbox"
    assert served.headers["referrer-policy"] == "no-referrer"
    assert served.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    "mime",
    [
        "image/svg+xml",
        "text/xml",
        "application/xml",
        "application/rss+xml",
        "text/plain",
        "text/plain,text/html",
        "image/png, text/html",
        "application/x-unknown",
    ],
)
async def test_an_attachment_a_browser_could_render_leaves_the_token_address(
    tmp_path: Path, mime: str
) -> None:
    app, token = _app(tmp_path)
    address = f"/api/sessions/s1/attachments/{_save(app, 'f', mime)}?token={token}"

    _assert_left_the_token_address(token, *await _follow(app, address))


@pytest.mark.parametrize(
    "name", ["a.svg", "a.xml", "a.xsl", "a.txt", "a.md", "a.unknown-kind"]
)
async def test_a_workspace_file_a_browser_could_render_leaves_the_token_address(
    tmp_path: Path, name: str
) -> None:
    app, token = _app(tmp_path)
    (tmp_path / "ws" / name).write_bytes(PAGE)
    address = f"/api/sessions/s1/workspace/file?path={name}&raw=1&token={token}"

    _assert_left_the_token_address(token, *await _follow(app, address))


@pytest.mark.parametrize(
    ("name", "mime"),
    [
        ("a.png", "image/png"),
        ("a.jpg", "image/jpeg"),
        ("a.webp", "image/webp"),
        ("a.gif", "image/gif"),
        ("a.pdf", "application/pdf"),
        ("a.mp4", "video/mp4"),
    ],
)
async def test_a_picture_pdf_or_video_is_served_at_the_token_address(
    tmp_path: Path, name: str, mime: str
) -> None:
    app, token = _app(tmp_path)
    (tmp_path / "ws" / name).write_bytes(PAGE)
    attachment = f"/api/sessions/s1/attachments/{_save(app, name, mime)}?"
    workspace = f"/api/sessions/s1/workspace/file?path={name}&raw=1&"

    for address in (attachment, workspace):
        first, served = await _follow(app, f"{address}token={token}")
        assert first is served and served.status_code == 200, address


async def test_a_file_sent_on_for_its_name_is_not_read_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, token = _app(tmp_path)
    (tmp_path / "ws" / "a.txt").write_bytes(PAGE)
    read: list[str] = []
    read_raw = LocalWorkspaceFilesystem.read_raw

    async def recording(self: LocalWorkspaceFilesystem, base: str, rel: str) -> RawFile:
        read.append(rel)
        return await read_raw(self, base, rel)

    monkeypatch.setattr(LocalWorkspaceFilesystem, "read_raw", recording)
    address = f"/api/sessions/s1/workspace/file?path=a.txt&raw=1&token={token}"

    async with _client(app) as client:
        sent_on = await client.get(address)

    assert sent_on.status_code == 303 and read == []


async def test_a_picture_s_name_linked_to_a_page_leaves_the_token_address(
    tmp_path: Path,
) -> None:
    app, token = _app(tmp_path, workspace_follow_symlinks=True)
    (tmp_path / "ws" / "pic.png").symlink_to(tmp_path / "ws" / "page.html")
    address = f"/api/sessions/s1/workspace/file?path=pic.png&raw=1&token={token}"

    async with _client(app) as client:
        sent_on = await client.get(address)

    assert sent_on.status_code == 303
    assert token not in sent_on.headers["location"]


def test_the_token_address_takes_a_type_only_whole() -> None:
    for mime in ("Image/PNG", "image/png; x=y", "audio/webm;codecs=opus"):
        assert stays_at_token_address(mime), mime
    for mime in ("image/heic", "image/heif", "image/tiff"):
        assert stays_at_token_address(mime), mime
    for mime in ("image/svg+xml", "video/x+xml", "image/png, text/html", "png", ""):
        assert not stays_at_token_address(mime), mime


def test_only_an_exact_pdf_type_is_left_unsandboxed() -> None:
    assert "Content-Security-Policy" not in served_file_headers("application/pdf")
    assert served_file_headers("application/pdf")["Referrer-Policy"] == "no-referrer"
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


@pytest.mark.parametrize(
    ("name", "mime"),
    [("p.html", "text/html"), ("p.svg", "image/svg+xml"), ("p.txt", "text/plain")],
)
def test_the_cli_downloads_a_file_that_leaves_the_token_address(
    tmp_path: Path, name: str, mime: str
) -> None:
    app, token = _app(tmp_path)
    attachment_id = _save(app, name, mime)
    client = WaypointClient(
        app.state.context.settings,
        token=token,
        # The CLI's own client follows no redirect unless asked to.
        client=TestClient(app, follow_redirects=False),
    )

    content, filename = client.download_attachment("s1", attachment_id)

    assert content == PAGE and filename == name
