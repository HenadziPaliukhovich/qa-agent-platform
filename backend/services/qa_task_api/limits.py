"""Size limits and security headers of the published service."""
from __future__ import annotations

import os

from fastapi.responses import JSONResponse

MAX_JSON_BYTES = 6 * 1024 * 1024
MAX_UPLOAD_BYTES = 26 * 1024 * 1024
UPLOAD_PATHS = ("/upload", "/extract")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}
if os.getenv("HTTPS_ONLY", "").lower() in ("1", "true", "yes"):
    SECURITY_HEADERS["Strict-Transport-Security"] = "max-age=31536000"


class SecurityHeadersMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                headers += [(name.lower().encode(), value.encode()) for name, value in SECURITY_HEADERS.items()]
                if scope["path"].startswith("/api/") and b"cache-control" not in present:
                    headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        limit = MAX_UPLOAD_BYTES if scope["path"].endswith(UPLOAD_PATHS) else MAX_JSON_BYTES
        length = dict(scope["headers"]).get(b"content-length", b"0")
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise _TooLarge
            return message

        async def note_start(message):
            nonlocal started
            started = True
            await send(message)

        try:
            if length.isdigit() and int(length) > limit:
                raise _TooLarge
            await self.app(scope, limited_receive, note_start)
        except _TooLarge:
            if started:
                raise
            message = f"The request is larger than {limit // 1024 // 1024} MB"
            await JSONResponse(
                {"detail": {"error": {"code": "too_large", "message": message, "details": {}}}}, status_code=413,
            )(scope, receive, send)
