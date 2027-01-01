"""Refusals a client can act on: each carries a code beside its sentence."""

from typing import Literal

from fastapi import HTTPException, status

RefusalCode = Literal[
    # A password-auth SSH target has to be connected first.
    "ssh-master-required",
    # The question or approval is no longer waiting for a reply.
    "request-closed",
    # The reply can only be given in the session's terminal.
    "request-in-terminal",
    # Something the session waits on has to be answered first.
    "waiting-on-dialog",
]


class RefusalError(HTTPException):
    """An ``HTTPException`` whose response also names what to do about it.

    The ``detail`` stays the sentence or token older clients read.
    """

    def __init__(
        self,
        status_code: int,
        detail: str,
        code: RefusalCode,
        *,
        session_id: str | None = None,
        launch_target_id: str | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code
        self.session_id = session_id
        self.launch_target_id = launch_target_id

    def body(self) -> dict[str, str]:
        body = {"detail": str(self.detail), "code": self.code}
        if self.session_id is not None:
            body["session_id"] = self.session_id
        if self.launch_target_id is not None:
            body["launch_target_id"] = self.launch_target_id
        return body


def request_closed(detail: str, session_id: str) -> RefusalError:
    """The refusal of a reply to a request that no longer waits for one."""
    return RefusalError(
        status.HTTP_400_BAD_REQUEST, detail, "request-closed", session_id=session_id
    )
