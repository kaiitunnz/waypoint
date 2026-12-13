from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from waypoint.attachments import ResolvedAttachment, append_attachment_paths
from waypoint.backends.base import ShellOutputUnavailable
from waypoint.backends.codex.adapter import CodexBusyError, CodexCompactingError
from waypoint.schemas import SessionRecord
from waypoint.transports.base import CompactionTransport, TransportAdapter

if TYPE_CHECKING:
    from waypoint.backends.codex.adapter import CodexAppServerAdapter
    from waypoint.backends.codex.plugin import CodexPlugin
    from waypoint.runtime import SessionRuntime


class CodexTransport(TransportAdapter):
    is_structured = True
    supports_resume = False
    # An idle Codex stays idle until it gets input, and rejects an early
    # /compact.
    compaction = CompactionTransport(quiet_seconds=2, settle_seconds=2)

    def __init__(self, runtime: SessionRuntime, plugin: CodexPlugin) -> None:
        self._runtime = runtime
        self._plugin = plugin

    @property
    def adapter(self) -> CodexAppServerAdapter:
        # Late binding so tests can swap ``plugin.adapter`` after setup;
        # the codex plugin always holds a real adapter post-setup so the
        # cast is safe in the live-session path.
        adapter = self._plugin.adapter
        if adapter is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="codex adapter is not initialized",
            )
        return adapter

    async def send_input(
        self,
        session: SessionRecord,
        text: str,
        attachments: list[ResolvedAttachment] | None = None,
    ) -> None:
        turn_params = self._plugin.turn_params_for(session)
        try:
            if attachments:
                await self.adapter.send_input_items(
                    session.id,
                    _input_items(text, attachments),
                    turn_params=turn_params,
                )
            else:
                await self.adapter.send_input(session.id, text, turn_params=turn_params)
        except Exception as exc:
            raise input_http_error(exc) from exc

    async def run_shell_command(self, session: SessionRecord, command: str) -> None:
        try:
            await self.adapter.run_shell_command(session.id, command)
        except ShellOutputUnavailable:
            raise
        except Exception as exc:
            raise input_http_error(exc) from exc

    async def interrupt(self, session: SessionRecord) -> None:
        await self.adapter.interrupt(session.id)

    async def terminate(self, session: SessionRecord) -> None:
        await self.adapter.terminate_session(session.id)

    async def respond_to_approval(
        self,
        session: SessionRecord,
        decision: str,
        text: str | None,
        approval_id: str | None = None,
    ) -> bool:
        return await self.adapter.respond_to_approval(
            session.id, decision, text, approval_id
        )

    def has_pending_approval(self, session: SessionRecord) -> bool:
        return self.adapter.has_pending_approval(session.id)

    def pending_approval_ids(self, session: SessionRecord) -> tuple[str, ...]:
        adapter = self._plugin.adapter
        return adapter.pending_approval_ids(session.id) if adapter else ()


def input_http_error(exc: Exception) -> HTTPException:
    """The HTTP error for input Codex refused."""
    if isinstance(exc, CodexCompactingError | CodexBusyError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _input_items(
    text: str, attachments: list[ResolvedAttachment]
) -> list[dict[str, Any]]:
    # Codex natively accepts local images via ``localImage`` items; other
    # files have no item type, so their host paths are appended to the text.
    images = [item for item in attachments if item.is_image]
    files = [item for item in attachments if not item.is_image]
    body = append_attachment_paths(text, files)
    items: list[dict[str, Any]] = []
    # Omit the text item entirely on an image-only turn so the app server
    # doesn't see a blank turn (an empty string is not a valid input item).
    if body:
        items.append({"type": "text", "text": body})
    items.extend({"type": "localImage", "path": str(image.path)} for image in images)
    return items
