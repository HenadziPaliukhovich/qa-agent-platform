"""Shared steps of the browser tests. They need a running stack and the ADMIN_PASSWORD of its .env file."""
import os
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect, sync_playwright

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8001")
ADMIN = os.getenv("ADMIN_USERNAME", "admin")


def _first_password() -> str:
    if os.getenv("ADMIN_PASSWORD"):
        return os.environ["ADMIN_PASSWORD"]
    for line in (Path(__file__).parents[1] / ".env").read_text().splitlines():
        if line.startswith("ADMIN_PASSWORD="):
            return line.partition("=")[2]
    raise RuntimeError("Set ADMIN_PASSWORD")


# The first login demands a new password; the tests can run again on the same stack.
CHANGED_PASSWORD = f"{_first_password()}-changed"


def log_in(page: Page, username: str, password: str) -> None:
    form = page.locator("#login-form")
    form.get_by_label("User name").fill(username)
    form.get_by_label("Password").fill(password)
    form.get_by_role("button", name="Log in").click()


def choose_password(page: Page, current: str, new: str) -> None:
    form = page.locator("#password-form")
    form.get_by_label("Current password").fill(current)
    form.locator('[name="new_password"]').fill(new)
    form.get_by_label("New password again").fill(new)
    form.get_by_role("button", name="Save and continue").click()


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or None)
        yield browser
        browser.close()


@pytest.fixture(scope="session")
def new_page(browser: Browser):
    """Opens the console in a separate browser session and fails the run on any script error."""
    errors = []
    contexts = []

    def open_page(**options) -> Page:
        context = browser.new_context(**{"viewport": {"width": 1440, "height": 1000}, **options})
        contexts.append(context)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if "Content Security Policy" in message.text else None)
        page.goto(BASE_URL)
        return page

    yield open_page
    for context in contexts:
        context.close()
    assert errors == []


@pytest.fixture(scope="module")
def page(new_page) -> Page:
    """The console after the login of the lead."""
    page = new_page()
    log_in(page, ADMIN, CHANGED_PASSWORD)
    navigation, error = page.get_by_role("navigation", name="Main"), page.locator(".form-error:not([hidden])")
    expect(navigation.or_(error)).to_be_visible()
    if error.count():
        log_in(page, ADMIN, _first_password())
        choose_password(page, _first_password(), CHANGED_PASSWORD)
    expect(page.get_by_role("heading", level=1)).to_have_text("Work")
    return page
