"""Logs as one JSON object per line. Texts of tasks and documents, passwords and tokens are never logged."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone

_STANDARD_FIELDS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "color_message"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "service": os.getenv("SERVICE_NAME", record.name),
            "message": record.getMessage(),
        }
        entry.update({key: value for key, value in vars(record).items() if key not in _STANDARD_FIELDS})
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


def configure_logs() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), handlers=[handler], force=True)
    # The library reports every poll of an idle queue.
    logging.getLogger("kafka").setLevel(logging.WARNING)
    logging.getLogger("pypdf").setLevel(logging.ERROR)


class AccessLogMiddleware:
    """One line per request with the time it took. Health checks are left out."""

    def __init__(self, app):
        self.app = app
        self.logger = logging.getLogger("access")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in ("/health", "/ready"):
            return await self.app(scope, receive, send)
        started = time.monotonic()
        status = 500

        async def send_and_note(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_note)
        finally:
            user = scope.get("state", {}).get("user") or {}
            self.logger.info("request", extra={
                "method": scope["method"], "path": scope["path"], "status": status,
                "ms": round((time.monotonic() - started) * 1000), **({"user": user["username"]} if user else {}),
            })
