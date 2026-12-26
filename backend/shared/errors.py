"""Answers to values that the database does not accept."""
from fastapi import Request
from fastapi.responses import JSONResponse


def refuse_text(_: Request, __: Exception) -> JSONResponse:
    """For psycopg.DataError: a zero byte in a text, or a value longer than its column."""
    message = "A text is too long or contains characters that cannot be stored"
    return JSONResponse({"detail": {"error": {"code": "invalid_text", "message": message, "details": {}}}}, status_code=400)
