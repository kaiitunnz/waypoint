import asyncio
import gzip
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from waypoint.api import create_app
from waypoint.compression import JsonGZipMiddleware
from waypoint.settings import Settings

BIG = {"events": [{"text": "a streamed piece"}] * 200}


def _app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.add_middleware(JsonGZipMiddleware, minimum_size=1024, compresslevel=5)
    download = tmp_path / "notes.txt"
    download.write_text("plain text " * 1000)

    @app.get("/big")
    async def big() -> Any:
        return BIG

    @app.get("/small")
    async def small() -> Any:
        return {"status": "ok"}

    @app.get("/error")
    async def error() -> Any:
        return JSONResponse(BIG, status_code=409)

    @app.get("/text")
    async def text() -> Any:
        return Response("plain text " * 1000, media_type="text/plain")

    @app.get("/download")
    async def get_download() -> Any:
        return FileResponse(download)

    @app.get("/stream")
    async def stream() -> Any:
        async def chunks() -> AsyncIterator[str]:
            for index in range(3):
                yield f"line {index}\n"

        # A type plain gzip middleware would compress.
        return StreamingResponse(chunks(), media_type="text/plain")

    return app


async def _get(app: FastAPI, path: str, accept: str = "gzip") -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers={"Accept-Encoding": accept})


@pytest.mark.asyncio
async def test_large_json_is_compressed(tmp_path: Path) -> None:
    app = _app(tmp_path)
    for path in ("/big", "/error"):
        response = await _get(app, path)

        assert response.headers["content-encoding"] == "gzip"
        assert response.headers["vary"] == "Accept-Encoding"
        assert int(response.headers["content-length"]) < len(json.dumps(BIG)) // 5
        assert response.json() == BIG


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "accept"),
    [
        ("/small", "gzip"),
        ("/big", "identity"),
        ("/text", "gzip"),
        ("/download", "gzip"),
        ("/stream", "gzip"),
    ],
)
async def test_other_responses_are_sent_as_they_are(
    tmp_path: Path, path: str, accept: str
) -> None:
    response = await _get(_app(tmp_path), path, accept)

    assert response.status_code == 200
    assert "content-encoding" not in response.headers


@pytest.mark.asyncio
async def test_streaming_response_keeps_its_chunks(tmp_path: Path) -> None:
    sent: list[bytes] = []
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/stream",
        "query_string": b"",
        "headers": [(b"accept-encoding", b"gzip")],
    }

    requests = [{"type": "http.request", "body": b""}]

    async def receive() -> dict[str, Any]:
        if requests:
            return requests.pop()
        # No disconnect: the client stays until the stream ends.
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def send(message: Any) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            sent.append(message["body"])

    await _app(tmp_path)(scope, receive, send)

    assert sent == [b"line 0\n", b"line 1\n", b"line 2\n"]


@pytest.mark.asyncio
async def test_api_compresses_its_json(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "GET", "/openapi.json", headers={"Accept-Encoding": "gzip"}
        ) as response:
            raw = b"".join([chunk async for chunk in response.aiter_raw()])

    assert response.headers["content-encoding"] == "gzip"
    assert json.loads(gzip.decompress(raw))["info"]["title"] == "Waypoint API"
