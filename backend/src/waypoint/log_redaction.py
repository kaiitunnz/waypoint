"""Takes the token and file keys out of the request addresses Uvicorn logs."""

import copy
import logging
import re
from typing import Any

import uvicorn.config

_CREDENTIAL_PARAMS = re.compile(r"([?&](?:token|key)=)[^&\s\"']+")


class RedactCredentials(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_redacted(arg) for arg in record.args)
        return True


def _redacted(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return _CREDENTIAL_PARAMS.sub(r"\1...", value)


def redacted_log_config() -> dict[str, Any]:
    """Uvicorn's logging with :class:`RedactCredentials` on every handler."""
    config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    config["filters"] = {"credentials": {"()": RedactCredentials}}
    for handler in config["handlers"].values():
        handler["filters"] = ["credentials"]
    return config
