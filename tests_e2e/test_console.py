"""The whole user journey in a real browser, against a running stack.

    pip install -r requirements-e2e.txt && playwright install chromium
    python -m pytest tests_e2e

BASE_URL selects the console, TASK_TIMEOUT_SECONDS the time that one task may take.
"""
import csv
import os
import re
import uuid

import pytest
from playwright.sync_api import Page, expect, sync_playwright

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8001")
TASK_TIMEOUT_MS = float(os.getenv("TASK_TIMEOUT_SECONDS", "60")) * 1000

LIMIT_RULE = "The daily purchase limit is 500 EUR per player and resets at midnight UTC."
REQUIREMENT = "Players buy chip packs by card. A failed payment shows a retry message. Purchases stop at the daily limit."


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or None)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(BASE_URL)
        expect(page.locator("#status")).to_have_text("Ready.")
        yield page
        browser.close()
        assert errors == []


@pytest.fixture(scope="module", autouse=True)
def domain(page: Page) -> str:
    """Create a domain with its own document and a shared one."""
    suffix = uuid.uuid4().hex[:6]
    name = f"Payments {suffix}"
    form = page.locator("#domain-form")
    form.get_by_label("Name").fill(name)
    form.get_by_label("Description").fill("Chip purchases")
    form.get_by_role("button", name="Create domain").click()
    expect(page.locator("#status")).to_contain_text(f"Created domain {name}")

    add_document(page, "Purchase limits", LIMIT_RULE)
    add_document(page, f"Payment glossary {suffix}", "A chip pack is a bundle of chips.", scope="shared")
    return name


def add_document(page: Page, title: str, text: str, scope: str = "domain") -> None:
    form = page.locator("#context-form")
    form.get_by_label("Title").fill(title)
    form.get_by_label("Available to").select_option(scope)
    form.get_by_label("Text", exact=True).fill(text)
    form.get_by_role("button", name="Save document").click()
    expect(page.locator("#status")).to_have_text(f"Saved {title}.")
    expect(page.locator("#context-list")).to_contain_text(title)


def run_task(page: Page) -> str:
    """Run the filled form, wait for a result of the model and return its text."""
    page.locator("#task-form").get_by_role("button", name="Run task").click()
    expect(page.locator("#status")).to_contain_text("started.")
    expect(page.locator("#result-state")).to_have_text(re.compile("completed|failed"), timeout=TASK_TIMEOUT_MS)
    result = page.locator("#result-view")
    expect(page.locator("#result-state")).to_have_text("completed")
    expect(result.get_by_text("fallback", exact=True)).to_have_count(0)
    expect(result.get_by_text("Summary", exact=True)).to_be_visible()
    summary = result.locator(".item", has=page.get_by_text("Summary", exact=True)).inner_text()
    assert re.search(r"\b(the|is|are|of|for)\b", summary), f"not in English: {summary}"
    return result.inner_text()


def choose(page: Page, task_type: str, **fields: str) -> None:
    form = page.locator("#task-form")
    form.get_by_label("Task type").select_option(task_type)
    for name, value in fields.items():
        form.locator(f'[name="{name.replace("__", ".")}"]').fill(value)


def download(page: Page, link: str) -> str:
    with page.expect_download() as info:
        page.get_by_role("link", name=link).click()
    with open(info.value.path(), encoding="utf-8", newline="") as file:
        return file.read()


def test_model_is_ready(page: Page):
    expect(page.locator("#model-status")).to_contain_text("Model ready")


def test_analysis_leads_to_test_cases_and_their_review(page: Page):
    choose(page, "requirements_analysis", title="Buy chips", requirement_text=REQUIREMENT,
           acceptance_criteria="Player can pay by card\nPurchase above the daily limit is blocked")
    text = run_task(page)
    assert "Questions for refinement" in text
    expect(page.locator("#used-context")).to_contain_text("Purchase limits")
    expect(page.locator("#used-context")).to_contain_text("Payment glossary")
    assert "## Summary" in download(page, "Download Markdown")

    page.get_by_role("button", name="Generate test cases from this").click()
    expect(page.locator('#task-form [name="requirement_text"]')).to_have_value(REQUIREMENT)
    run_task(page)
    cases = page.locator(".test-case")
    rows = list(csv.reader(download(page, "Download test cases (CSV)").splitlines(keepends=True)))
    assert len(rows) == cases.count() + 1 > 1

    page.get_by_role("button", name="Review these test cases").click()
    assert "Improvement actions" in run_task(page)


def test_plan(page: Page):
    choose(page, "test_plan", title="Release 3.4", requirement_text=REQUIREMENT, platforms="iOS, Android")
    assert "Scope in" in run_task(page)


def test_report_keeps_the_entered_numbers_and_leads_to_release_readiness(page: Page):
    choose(page, "test_report", title="Release 3.4", executed_scope="Card purchase\nRetry message",
           observed_results__passed="41", observed_results__failed="4", observed_results__blocked="2",
           open_defects="BUG-17 high: chips are credited twice after a retry")
    text = run_task(page)
    for line in ("Passed: 41", "Failed: 4", "Blocked: 2"):
        assert line in text

    page.get_by_role("button", name="Assess release readiness").click()
    assert "Release decision" in run_task(page)


def test_only_selected_documents_are_used(page: Page):
    add_document(page, "Unrelated words", "Zebra quartz.")
    choose(page, "requirements_analysis", title="Buy chips", requirement_text=REQUIREMENT)
    form = page.locator("#task-form")
    form.get_by_label("Knowledge for this task").select_option("manual_selection")
    form.get_by_label("Unrelated words").check()
    run_task(page)
    expect(page.locator("#used-context summary")).to_have_text(["Unrelated words"])
    form.get_by_label("Knowledge for this task").select_option("domain_default")


def test_documents_can_be_changed_and_deleted(page: Page):
    item = page.locator("#context-list .item").filter(has_text="Unrelated words")
    item.get_by_role("button", name="Edit").click()
    form = page.locator("#context-form")
    expect(form.get_by_label("Text", exact=True)).to_have_value("Zebra quartz.")
    form.get_by_label("Text", exact=True).fill("Zebra quartz two.")
    form.get_by_role("button", name="Save document").click()
    expect(item).to_contain_text("v2")
    item.get_by_role("button", name="Delete").click()
    expect(item).to_have_count(0)


def test_settings_and_archive(page: Page, domain: str):
    profile = page.locator("#profile-form")
    profile.get_by_label("Instructions for the model").fill("Check iOS and Android separately.")
    profile.get_by_role("button", name="Save profile").click()
    expect(page.locator("#status")).to_have_text("Profile saved.")

    run = page.locator("#task-form").get_by_role("button", name="Run task")
    page.get_by_role("button", name="Archive domain").click()
    expect(run).to_be_disabled()
    page.get_by_role("button", name="Restore domain").click()
    expect(run).to_be_enabled()

    page.reload()
    expect(page.locator("#status")).to_have_text("Ready.")
    page.locator("#domains-list button").filter(has_text=domain).click()
    expect(profile.get_by_label("Instructions for the model")).to_have_value("Check iOS and Android separately.")


def test_failed_model_can_be_retried(page: Page, domain: str):
    response = page.request.post(f"{BASE_URL}/api/tasks", data={
        "task_type": "test_plan", "model_provider": "unknown", "input": {"title": "Retry me", "requirement_text": "x"},
    })
    task_id = response.json()["task_id"]
    page.locator("#task-refresh").click()
    task = page.locator("#task-list .item").filter(has_text=task_id)
    task.get_by_role("button", name="Open").click()
    expect(page.locator("#result-view")).to_contain_text("this is a template", timeout=TASK_TIMEOUT_MS)
    page.locator("#result-view").get_by_role("button", name="Retry").click()
    expect(page.locator("#result-view")).not_to_contain_text(task_id)
