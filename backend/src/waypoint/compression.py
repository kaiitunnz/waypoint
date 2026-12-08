"""Gzip for the API's JSON responses."""

from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware, GZipResponder
from starlette.types import Message, Receive, Scope, Send


class JsonGZipMiddleware(GZipMiddleware):
    """Starlette's gzip held to JSON responses: downloads of any other type pass
    through untouched. WebSockets are not HTTP and are never touched."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or "gzip" not in Headers(scope=scope).get(
            "Accept-Encoding", ""
        ):
            await super().__call__(scope, receive, send)
            return
        responder = _JsonGZipResponder(
            self.app,
            self.minimum_size,
            compresslevel=self.compresslevel,
            thread_minimum_size=self.thread_minimum_size,
        )
        await responder(scope, receive, send)


class _JsonGZipResponder(GZipResponder):
    async def send_with_compression(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            content_type = Headers(raw=message.get("headers", [])).get(
                "content-type", ""
            )
            media_type = content_type.partition(";")[0].strip().lower()
            # Starlette filters by exclusion alone, so anything else is excluded
            # as it is seen.
            if media_type != "application/json" and not media_type.endswith("+json"):
                self.exclude_content_types = (media_type,)
        await super().send_with_compression(message)
