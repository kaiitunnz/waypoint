from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class DaemonRequest:
    command: str
    args: list[str] = field(default_factory=list)
    home: str | None = None
    wait: bool = False

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"command": self.command, "args": list(self.args)}
        if self.home is not None:
            payload["home"] = self.home
        if self.wait:
            payload["wait"] = True
        return payload


@dataclass(slots=True)
class DaemonLog:
    stream: str
    line: str

    def to_payload(self) -> dict[str, Any]:
        return {"type": "log", "stream": self.stream, "line": self.line}


@dataclass(slots=True)
class DaemonResult:
    ok: bool
    returncode: int = 0
    error: str | None = None
    # Which daemon process answered a ping; it changes when one re-executes.
    instance: str | None = None

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "DaemonResult":
        return cls(
            ok=bool(payload.get("ok", False)),
            returncode=int(payload.get("returncode", 0)),
            error=payload.get("error"),
            instance=payload.get("instance"),
        )

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "result",
            "ok": self.ok,
            "returncode": self.returncode,
        }
        if self.error is not None:
            payload["error"] = self.error
        if self.instance is not None:
            payload["instance"] = self.instance
        return payload
