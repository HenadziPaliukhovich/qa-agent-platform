#!/usr/bin/env python3
"""Login for the scripts of this folder.

User: QA_USER and QA_PASSWORD, or the first user with ADMIN_PASSWORD from .env. After the first login in the
console that password is no longer valid, so set QA_PASSWORD then.

Python: call log_in(), then urlopen sends the session with every request.
Shell:  python3 scripts/session.py > "$CURL_HOME/.curlrc", then curl does the same.
"""
import json
import os
import sys
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, install_opener, urlopen

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8001")


def _setting(name: str) -> str:
    if os.getenv(name):
        return os.environ[name]
    env_file = Path(__file__).resolve().parents[1] / ".env"
    for line in env_file.read_text().splitlines() if env_file.exists() else []:
        if line.startswith(f"{name}="):
            return line.partition("=")[2]
    return ""


def log_in(base_url: str = BASE_URL) -> dict[str, str]:
    """Returns the headers of the new session."""
    user = os.getenv("QA_USER") or _setting("ADMIN_USERNAME") or "admin"
    password = os.getenv("QA_PASSWORD") or _setting("ADMIN_PASSWORD")
    request = Request(
        f"{base_url}/api/auth/login",
        data=json.dumps({"username": user, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            body, cookies = json.load(response), SimpleCookie(response.headers["Set-Cookie"])
    except HTTPError as error:
        sys.exit(f"Login of {user} failed (HTTP {error.code}). Set QA_USER and QA_PASSWORD.")
    if body["user"]["must_change_password"]:
        sys.exit(f"{user} has a temporary password. Log in at {base_url}, choose a new one and set QA_PASSWORD.")
    headers = {
        "Cookie": "; ".join(f"{name}={cookie.value}" for name, cookie in cookies.items()),
        "X-CSRF-Token": body["csrf_token"],
    }
    opener = build_opener()
    opener.addheaders = list(headers.items())
    install_opener(opener)
    return headers


if __name__ == "__main__":
    for name, value in log_in(sys.argv[1] if len(sys.argv) > 1 else BASE_URL).items():
        print(f'header = "{name}: {value}"')
