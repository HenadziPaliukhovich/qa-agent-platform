"""Users, sessions and the access rules of the console.

Every request needs a session except the page itself and the login. A request that changes something also needs
the X-CSRF-Token header of that session. Two roles: a member works with tasks and documents, a lead also approves
results, archives domains, deletes tasks and manages the users.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from backend.services.qa_task_api import db

logger = logging.getLogger("qa-task-api")
router = APIRouter()

HTTPS_ONLY = os.getenv("HTTPS_ONLY", "").lower() in ("1", "true", "yes")
# The prefix makes browsers accept the cookie only over HTTPS and only from this host.
SESSION_COOKIE = "__Host-qa_session" if HTTPS_ONLY else "qa_session"
SESSION_IDLE_DAYS = 7
SESSION_MAX_DAYS = 30
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 200

THROTTLE_MINUTES = 15
MAX_FAILURES = 10
MAX_FAILURES_PER_ADDRESS = 30
# High, so that a stranger cannot easily lock out a user from another address.
MAX_FAILURES_PER_USER = 100

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_API = {"/api/auth/login", "/api/auth/me"}
# What a user with a temporary password may do.
PASSWORD_CHANGE_API = {"/api/auth/password", "/api/auth/logout", "/api/auth/me"}


def api_error(status: int, code: str, message: str, **details: Any) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": {"code": code, "message": message, "details": details}})


# --- Passwords ---------------------------------------------------------------

_SCRYPT = {"n": 2**15, "r": 8, "p": 3}
# One check takes 32 MB, so many logins at once must wait.
_scrypt_slots = threading.Semaphore(2)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _scrypt_slots:
        return hashlib.scrypt(password.encode(), salt=salt, maxmem=2**26, n=n, r=r, p=p)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = _scrypt(password, salt, **_SCRYPT)
    return "$".join(["scrypt", *(str(_SCRYPT[name]) for name in "nrp"), *(base64.b64encode(part).decode() for part in (salt, key))])


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, key = stored.split("$")
        actual = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(actual, base64.b64decode(key))
    except ValueError:
        return False


# An unknown user takes as long to check as a known one.
_UNKNOWN_USER_HASH = hash_password(secrets.token_hex(16))


def _check_new_password(password: str, username: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise api_error(400, "weak_password", f"The password needs at least {MIN_PASSWORD_LENGTH} characters")
    if username.lower() in password.lower() or len(set(password)) < 5:
        raise api_error(400, "weak_password", "The password is too easy to guess")


def _temporary_password() -> str:
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(4))


# --- Sessions ----------------------------------------------------------------

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _start_session(cur, user_id: str, response: Response) -> str:
    token, csrf_token = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    cur.execute(
        "insert into sessions (token_hash, user_id, csrf_token) values (%s, %s, %s)", (_hash_token(token), user_id, csrf_token),
    )
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_MAX_DAYS * 86400, httponly=True, secure=HTTPS_ONLY, samesite="strict", path="/",
    )
    return csrf_token


def _find_session(token: str) -> dict | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select u.user_id, u.username, u.display_name, u.role, u.must_change_password, s.csrf_token, s.token_hash,
                       s.last_seen_at < now() - interval '10 minutes'
                from sessions s
                join users u on u.user_id = s.user_id
                where s.token_hash = %s and u.active
                  and s.last_seen_at > now() - make_interval(days => %s)
                  and s.created_at > now() - make_interval(days => %s)
                """,
                (_hash_token(token), SESSION_IDLE_DAYS, SESSION_MAX_DAYS),
            )
            row = cur.fetchone()
            if row and row[7]:
                cur.execute("update sessions set last_seen_at = now() where token_hash = %s", (row[6],))
                conn.commit()
    if not row:
        return None
    return dict(zip(("user_id", "username", "display_name", "role", "must_change_password", "csrf_token", "token_hash"), row))


def _is_same_origin(headers: dict[str, str]) -> bool:
    if headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
        return False
    origin = headers.get("origin")
    return origin is None or urlsplit(origin).netloc == headers.get("host")


class AuthMiddleware:
    """Puts the user into request.state.user, or answers 401 or 403."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(("/api/", "/openapi.json", "/docs", "/redoc")):
            return await self.app(scope, receive, send)

        request = Request(scope)
        path, changes = scope["path"], scope["method"] not in SAFE_METHODS
        token = request.cookies.get(SESSION_COOKIE)
        user = await run_in_threadpool(_find_session, token) if token else None
        scope.setdefault("state", {})["user"] = user

        error = None
        if changes and not _is_same_origin(request.headers):
            error = api_error(403, "foreign_origin", "Requests from other sites are not accepted")
        elif path in PUBLIC_API:
            pass
        elif not user:
            error = api_error(401, "login_required", "Log in to continue")
        elif changes and not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), user["csrf_token"].encode()):
            error = api_error(403, "csrf_token_invalid", "The page is out of date. Reload it and try again")
        elif user["must_change_password"] and path not in PASSWORD_CHANGE_API:
            error = api_error(403, "password_change_required", "Choose a new password first")
        if error:
            return await JSONResponse({"detail": error.detail}, status_code=error.status_code)(scope, receive, send)
        await self.app(scope, receive, send)


def current_user(request: Request) -> dict:
    return request.state.user


def require_lead(request: Request) -> dict:
    user = request.state.user
    if user["role"] != "lead":
        raise api_error(403, "lead_required", "Only a lead can do this")
    return user


# --- First user --------------------------------------------------------------

def create_first_user() -> None:
    """Create the lead from ADMIN_USERNAME and ADMIN_PASSWORD while there are no users."""
    username, password = os.getenv("ADMIN_USERNAME", "admin"), os.getenv("ADMIN_PASSWORD", "")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("lock table users in exclusive mode")
            cur.execute("select count(*) from users")
            if cur.fetchone()[0]:
                return
            if not password:
                logger.error("There are no users and ADMIN_PASSWORD is empty, nobody can log in. Run scripts/init-env.sh")
                return
            _insert_user(cur, username, username, password, "lead")
        conn.commit()
    logger.info("Created the first user", extra={"user": username})


def _insert_user(cur, username: str, display_name: str, password: str, role: str) -> str:
    user_id = f"user-{uuid4().hex[:12]}"
    cur.execute(
        """
        insert into users (user_id, username, display_name, password_hash, role, must_change_password)
        values (%s, %s, %s, %s, %s, true)
        """,
        (user_id, username, display_name, hash_password(password), role),
    )
    return user_id


# --- Login -------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(max_length=MAX_PASSWORD_LENGTH)


def _public_user(user: dict) -> dict:
    return {key: user[key] for key in ("user_id", "username", "display_name", "role", "must_change_password")}


def _address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _start_attempt(cur, username: str, address: str) -> int:
    """Refuse the attempt after too many failures, otherwise count it until it succeeds."""
    # Attempts are counted one by one, so parallel ones cannot pass the limit together.
    cur.execute("select pg_advisory_xact_lock(7411)")
    cur.execute(
        """
        select count(*) filter (where username = %(username)s and address = %(address)s),
               count(*) filter (where address = %(address)s),
               count(*) filter (where username = %(username)s)
        from login_failures
        where created_at > now() - make_interval(mins => %(minutes)s)
        """,
        {"username": username.lower(), "address": address, "minutes": THROTTLE_MINUTES},
    )
    both, by_address, by_user = cur.fetchone()
    if both >= MAX_FAILURES or by_address >= MAX_FAILURES_PER_ADDRESS or by_user >= MAX_FAILURES_PER_USER:
        logger.warning("Login refused after too many failures", extra={"user": username, "address": address})
        raise api_error(429, "too_many_attempts", f"Too many failed attempts. Try again in {THROTTLE_MINUTES} minutes")
    cur.execute(
        "insert into login_failures (username, address) values (%s, %s) returning failure_id", (username.lower(), address),
    )
    return cur.fetchone()[0]


@router.post("/api/auth/login")
def login(req: LoginRequest, request: Request, response: Response):
    username, address = req.username.strip(), _address(request)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            _start_attempt(cur, username, address)
            conn.commit()

            cur.execute(
                """
                select user_id, username, display_name, role, must_change_password, password_hash
                from users where lower(username) = lower(%s) and active
                """,
                (username,),
            )
            row = cur.fetchone()
            if not verify_password(req.password, row[5] if row else _UNKNOWN_USER_HASH) or not row:
                logger.warning("Login failed", extra={"user": username, "address": address})
                raise api_error(401, "invalid_credentials", "The user name or the password is wrong")

            cur.execute("delete from login_failures where username = %s and address = %s", (username.lower(), address))
            csrf_token = _start_session(cur, row[0], response)
            cur.execute("update users set last_login_at = now() where user_id = %s", (row[0],))
        conn.commit()
    user = dict(zip(("user_id", "username", "display_name", "role", "must_change_password"), row))
    return {"user": user, "csrf_token": csrf_token}


@router.get("/api/auth/me")
def who_am_i(request: Request):
    """The console asks this first; without a session the answer is empty, not an error."""
    user = request.state.user
    return {"user": _public_user(user), "csrf_token": user["csrf_token"]} if user else {"user": None, "csrf_token": None}


@router.post("/api/auth/logout")
def logout(request: Request, response: Response):
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from sessions where token_hash = %s", (request.state.user["token_hash"],))
        conn.commit()
    response.delete_cookie(SESSION_COOKIE, path="/", secure=HTTPS_ONLY, httponly=True, samesite="strict")
    return {"status": "logged_out"}


@router.post("/api/auth/password")
def change_password(req: PasswordChangeRequest, request: Request, response: Response):
    user = current_user(request)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            failure_id = _start_attempt(cur, user["username"], _address(request))
            conn.commit()
            cur.execute("select password_hash from users where user_id = %s", (user["user_id"],))
            if not verify_password(req.current_password, cur.fetchone()[0]):
                raise api_error(400, "invalid_credentials", "The current password is wrong")
            cur.execute("delete from login_failures where failure_id = %s", (failure_id,))
            conn.commit()
            _check_new_password(req.new_password, user["username"])
            if req.new_password == req.current_password:
                raise api_error(400, "weak_password", "The new password is the same as the current one")
            cur.execute(
                "update users set password_hash = %s, must_change_password = false where user_id = %s",
                (hash_password(req.new_password), user["user_id"]),
            )
            # Logs out every other browser.
            cur.execute("delete from sessions where user_id = %s", (user["user_id"],))
            csrf_token = _start_session(cur, user["user_id"], response)
        conn.commit()
    logger.info("Password changed", extra={"user": user["username"]})
    return {"user": {**_public_user(user), "must_change_password": False}, "csrf_token": csrf_token}


# --- User management ---------------------------------------------------------

class UserCreateRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(default="", max_length=255)
    role: Literal["lead", "member"] = "member"

    @field_validator("username")
    @classmethod
    def check_username(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[\w.@+-]{2,64}", value):
            raise ValueError("use letters, digits and . _ - @ + without spaces")
        return value


class UserUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    role: Literal["lead", "member"] | None = None
    active: bool | None = None


USER_COLUMNS = ("user_id", "username", "display_name", "role", "active", "must_change_password", "created_at", "last_login_at")


def _serialize_user(row) -> dict:
    user = dict(zip(USER_COLUMNS, row))
    return {**user, **{key: user[key].isoformat() if user[key] else None for key in ("created_at", "last_login_at")}}


def _get_user_or_404(cur, user_id: str) -> dict:
    cur.execute(f"select {', '.join(USER_COLUMNS)} from users where user_id = %s", (user_id,))
    row = cur.fetchone()
    if not row:
        raise api_error(404, "user_not_found", "User was not found")
    return _serialize_user(row)


@router.get("/api/users")
def list_users(request: Request):
    require_lead(request)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"select {', '.join(USER_COLUMNS)} from users order by active desc, lower(display_name)")
            return {"users": [_serialize_user(row) for row in cur.fetchall()]}


@router.post("/api/users")
def create_user(req: UserCreateRequest, request: Request):
    """Create a user with a temporary password, which is shown only in this answer."""
    lead = require_lead(request)
    password = _temporary_password()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            try:
                user_id = _insert_user(cur, req.username, req.display_name.strip() or req.username, password, req.role)
            except psycopg.errors.UniqueViolation as error:
                raise api_error(409, "username_taken", "This user name is already taken") from error
            user = _get_user_or_404(cur, user_id)
        conn.commit()
    logger.info("User created", extra={"user": lead["username"], "target": req.username, "role": req.role})
    return {"user": user, "temporary_password": password}


@router.patch("/api/users/{user_id}")
def update_user(user_id: str, req: UserUpdateRequest, request: Request):
    lead = require_lead(request)
    if user_id == lead["user_id"] and (req.role == "member" or req.active is False):
        raise api_error(409, "own_access", "You cannot take away your own access. Ask another lead")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            user = _get_user_or_404(cur, user_id)
            changes = req.model_dump(exclude_none=True)
            cur.execute(
                "update users set display_name = %s, role = %s, active = %s where user_id = %s",
                (*({**user, **changes}[key] for key in ("display_name", "role", "active")), user_id),
            )
            if req.active is False:
                cur.execute("delete from sessions where user_id = %s", (user_id,))
            user = _get_user_or_404(cur, user_id)
        conn.commit()
    logger.info("User changed", extra={"user": lead["username"], "target": user["username"], "changes": sorted(changes)})
    return {"user": user}


@router.post("/api/users/{user_id}/reset-password")
def reset_password(user_id: str, request: Request):
    lead = require_lead(request)
    password = _temporary_password()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            user = _get_user_or_404(cur, user_id)
            cur.execute(
                "update users set password_hash = %s, must_change_password = true where user_id = %s",
                (hash_password(password), user_id),
            )
            cur.execute("delete from sessions where user_id = %s", (user_id,))
            cur.execute("delete from login_failures where username = %s", (user["username"].lower(),))
        conn.commit()
    logger.info("Password reset", extra={"user": lead["username"], "target": user["username"]})
    return {"user": {**user, "must_change_password": True}, "temporary_password": password}
