"""The whole user journey in a real browser, against a running stack.

    pip install -r requirements-e2e.txt && playwright install chromium
    python -m pytest tests_e2e

BASE_URL selects the console, TASK_TIMEOUT_SECONDS the time that one task may take. The first password of the lead
comes from ADMIN_PASSWORD or from .env.
"""
import csv
import io
import os
import re
import uuid

import pytest
from playwright.sync_api import Page, expect

from tests_e2e.conftest import ADMIN, BASE_URL, CHANGED_PASSWORD, choose_password, log_in

TASK_TIMEOUT_MS = float(os.getenv("TASK_TIMEOUT_SECONDS", "60")) * 1000

LIMIT_RULE = "The daily purchase limit is 500 EUR per player and resets at midnight UTC."
REQUIREMENT = "Players buy chip packs by card. A failed payment shows a retry message. Purchases stop at the daily limit."
SUFFIX = uuid.uuid4().hex[:6]
STORY = f"PAY-{SUFFIX} Buy chips"


def toast(page: Page, text: str) -> None:
    expect(page.locator("#toasts")).to_contain_text(text)


def open_view(page: Page, name: str) -> None:
    page.get_by_role("navigation", name="Main").get_by_role("link", name=name).click()


@pytest.fixture(scope="module", autouse=True)
def domain(page: Page) -> str:
    """Create a domain with its own document and a shared one."""
    name = f"Payments {SUFFIX}"
    open_view(page, "Domains")
    page.get_by_role("button", name="New domain").click()
    form = page.locator("#domain-form")
    form.get_by_label("Name").fill(name)
    form.get_by_label("What it covers").fill("Chip purchases")
    form.get_by_role("button", name="Create domain").click()
    expect(page.get_by_role("heading", level=1)).to_have_text(name)

    add_document(page, "Purchase limits", LIMIT_RULE, name)
    add_document(page, f"Payment glossary {SUFFIX}", "A chip pack is a bundle of chips.", "All domains (shared)")
    return name


def add_document(page: Page, title: str, text: str, scope: str) -> None:
    open_view(page, "Knowledge")
    page.get_by_label("Documents of").select_option(scope)
    page.get_by_role("button", name="Write text").click()
    form = page.locator("#context-form")
    form.get_by_label("Title").fill(title)
    form.get_by_role("textbox", name="Text").fill(text)
    form.get_by_role("button", name="Save document").click()
    expect(page.locator("#context-list")).to_contain_text(title)


def run_task(page: Page) -> str:
    """Run the filled form, wait for a result of the model and return its text."""
    page.locator("#task-form").get_by_role("button", name="Run task").click()
    expect(page.locator("#result-state")).to_have_text(re.compile("Draft|Failed|No answer"), timeout=TASK_TIMEOUT_MS)
    expect(page.locator("#result-state")).to_have_text("Draft")
    result = page.locator("#result-view")
    expect(result.get_by_role("heading", name="Summary", exact=True)).to_be_visible()
    summary = result.locator(".lead").inner_text()
    assert re.search(r"\b(the|is|are|of|for)\b", summary), f"not in English: {summary}"
    return result.inner_text()


def choose(page: Page, task_type: str, **fields: str) -> None:
    open_view(page, "New task")
    form = page.locator("#task-form")
    form.locator(f'input[value="{task_type}"]').check(force=True)
    for name, value in fields.items():
        form.locator(f'[name="{name.replace("__", ".")}"]').fill(value)


def download(page: Page, link: str) -> str:
    page.locator(".menu summary").click()
    with page.expect_download() as info:
        page.get_by_role("link", name=link, exact=True).click()
    with open(info.value.path(), encoding="utf-8", newline="") as file:
        return file.read()


def rows_of(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def test_model_is_ready(page: Page):
    expect(page.locator("#model-status")).to_contain_text("Model ready")


def test_analysis_leads_to_test_cases_and_their_review(page: Page, domain: str):
    choose(page, "requirements_analysis", title="Buy chips", requirement_text=REQUIREMENT, story=STORY,
           acceptance_criteria="Player can pay by card\nPurchase above the daily limit is blocked")
    page.locator('#task-form [name="domain_id"]').select_option(domain)
    text = run_task(page)
    assert "Questions for refinement" in text
    expect(page.locator("#used-context")).to_contain_text("Purchase limits")
    expect(page.locator("#used-context")).to_contain_text("Payment glossary")
    assert "## Summary" in download(page, "Markdown")

    page.get_by_role("button", name="Write test cases from this").click()
    expect(page.locator('#task-form [name="requirement_text"]')).to_have_value(REQUIREMENT)
    expect(page.locator('#task-form [name="story"]')).to_have_value(STORY)
    run_task(page)
    cases = page.locator(".test-case").count()
    steps = page.locator(".test-case ol li").count()
    assert cases > 0
    assert len(rows_of(download(page, "CSV for a spreadsheet"))) == cases + 1
    assert rows_of(download(page, "CSV for Jira"))[0] == ["Summary", "Issue Type", "Priority", "Description", "Labels"]
    assert len(rows_of(download(page, "CSV for TestRail"))) == cases + 1
    assert len(rows_of(download(page, "CSV for Xray"))) == steps + 1

    page.get_by_role("button", name="Review these test cases").click()
    assert "Improvement actions" in run_task(page)


def test_result_is_edited_approved_and_restored(page: Page):
    open_view(page, "Work")
    page.get_by_role("tab", name="Stories").click()
    page.locator("#task-list .link.strong").filter(has_text=STORY).click()
    rows = page.locator("#task-list tbody tr")
    expect(rows).to_have_count(3)
    rows.filter(has_text="Test cases ·").get_by_role("link").click()
    expect(page.locator(".test-case").first).to_be_visible()
    before = page.locator(".test-case").count()

    page.get_by_role("button", name="Edit", exact=True).click()
    form = page.locator("#result-form")
    first = form.locator("[data-case]").first
    first.get_by_label("Title").fill("Exactly 500 EUR is accepted")
    first.get_by_label("Steps").fill("Open the shop\nBuy packs for 500 EUR")
    form.get_by_role("button", name="Add test case").click()
    last = form.locator("[data-case]").last
    last.get_by_label("Title").fill("500.01 EUR is blocked")
    last.get_by_label("Expected result").fill("A message about the limit is shown")
    form.get_by_placeholder("What did you change?").fill("Exact limit added")
    form.get_by_role("button", name="Save version 2").click()
    toast(page, "Version 2 saved.")
    expect(page.locator(".test-case")).to_have_count(before + 1)
    expect(page.locator("#result-view")).to_contain_text("Exactly 500 EUR is accepted")

    page.get_by_role("button", name="Approve").click()
    page.get_by_role("dialog").get_by_role("button", name="Approve").click()
    expect(page.locator("#result-state")).to_have_text("Approved")
    assert "500.01 EUR is blocked" in download(page, "Markdown")

    page.get_by_role("tab", name="Versions").click()
    versions = page.locator("#versions")
    expect(versions).to_contain_text("Exact limit added")
    versions.get_by_text("What changed").click()
    expect(versions.locator("ins").filter(has_text="Buy packs for 500 EUR")).to_have_count(1)
    versions.get_by_role("button", name="Restore").click()
    toast(page, "Restored as version 3.")
    expect(page.locator(".test-case")).to_have_count(before)
    # The approval belongs to version 2.
    expect(page.locator("#result-state")).to_have_text("Draft")


def test_search_finds_entered_text_and_results(page: Page):
    open_view(page, "Work")
    search = page.get_by_label("Search in tasks and results")
    search.fill(f"pay-{SUFFIX}")
    expect(page.locator("#task-list tbody tr")).to_have_count(3)
    search.fill("nothing-like-this-anywhere")
    expect(page.locator("#task-list")).to_contain_text("Nothing found")
    page.get_by_role("button", name="Clear the filters").click()
    expect(page.locator("#task-list tbody tr").first).to_be_visible()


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


def test_only_selected_documents_are_used(page: Page, domain: str):
    add_document(page, "Unrelated words", "Zebra quartz.", domain)
    choose(page, "requirements_analysis", title="Buy chips", requirement_text=REQUIREMENT)
    form = page.locator("#task-form")
    form.locator('[name="domain_id"]').select_option(domain)
    form.get_by_label("Knowledge").select_option("manual_selection")
    form.get_by_label("Unrelated words").check()
    run_task(page)
    expect(page.locator("#used-context summary")).to_have_text(["Unrelated words"])


def test_documents_can_be_changed_and_deleted(page: Page, domain: str):
    open_view(page, "Knowledge")
    page.get_by_label("Documents of").select_option(domain)
    item = page.locator("#context-list tr").filter(has_text="Unrelated words")
    item.get_by_role("button", name="Unrelated words", exact=True).click()
    form = page.locator("#context-form")
    expect(form.get_by_role("textbox", name="Text")).to_have_value("Zebra quartz.")
    form.get_by_role("textbox", name="Text").fill("Zebra quartz two.")
    form.get_by_role("button", name="Save document").click()
    expect(item).to_contain_text("version 2")
    item.get_by_role("button", name="Delete").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    expect(item).to_have_count(0)


def test_files_are_uploaded_replaced_and_refused(page: Page, domain: str):
    open_view(page, "Knowledge")
    page.get_by_label("Documents of").select_option(domain)
    files = page.locator("#files")
    files.set_input_files([
        {"name": "refunds.csv", "mimeType": "text/csv", "buffer": "Правило;Срок\nВозврат;14 дней".encode("cp1251")},
        {"name": "broken.pdf", "mimeType": "application/pdf", "buffer": b"not a pdf"},
    ])
    toast(page, "1 file added.")
    expect(page.locator("#uploads")).to_contain_text("broken.pdf: The file is damaged")
    files.set_input_files([{"name": "refunds.csv", "mimeType": "text/csv", "buffer": b"Rule,Days\nRefund,30"}])
    page.get_by_role("button", name="Replace", exact=True).click()
    item = page.locator("#context-list tr").filter(has_text="refunds")
    expect(item).to_contain_text("version 2")
    item.get_by_role("button", name="refunds", exact=True).click()
    expect(page.locator("#context-form").get_by_role("textbox", name="Text")).to_have_value("Rule | Days\nRule: Refund | Days: 30")
    page.get_by_role("dialog").get_by_role("button", name="Cancel").click()


def test_settings_and_archive(page: Page, domain: str):
    open_view(page, "Domains")
    page.get_by_role("link", name=domain).click()
    form = page.locator("#domain-edit-form")
    form.get_by_role("textbox", name="Instructions").fill("Check iOS and Android separately.")
    form.get_by_role("button", name="Save", exact=True).click()
    toast(page, "Domain saved.")

    page.get_by_role("button", name="Archive domain").click()
    page.get_by_role("dialog").get_by_role("button", name="Archive").click()
    expect(page.get_by_text("Archived: takes no new tasks")).to_be_visible()
    open_view(page, "New task")
    options = page.locator('#task-form [name="domain_id"] option')
    expect(options.last).to_have_text("No domain")
    assert domain not in options.all_inner_texts()
    page.go_back()
    page.get_by_role("button", name="Restore domain").click()
    expect(page.get_by_role("button", name="Archive domain")).to_be_visible()

    page.reload()
    expect(form.get_by_role("textbox", name="Instructions")).to_have_value("Check iOS and Android separately.")


def test_failed_model_can_be_retried(page: Page):
    token = page.request.get(f"{BASE_URL}/api/auth/me").json()["csrf_token"]
    response = page.request.post(f"{BASE_URL}/api/tasks", headers={"X-CSRF-Token": token}, data={
        "task_type": "test_plan", "model_provider": "unknown", "input": {"title": "Retry me", "requirement_text": "x"},
    })
    task_id = response.json()["task_id"]
    page.goto(f"{BASE_URL}/#/task/{task_id}")
    expect(page.locator("#result-state")).to_have_text("No answer", timeout=TASK_TIMEOUT_MS)
    expect(page.locator("#task-body")).to_contain_text("only a general template")
    page.get_by_role("button", name="Try again").click()
    expect(page).not_to_have_url(re.compile(task_id))


def test_input_survives_leaving_the_page(page: Page):
    choose(page, "test_plan", title="Kept title", requirement_text="Kept text")
    open_view(page, "Work")
    open_view(page, "New task")
    form = page.locator("#task-form")
    expect(form.locator('[name="title"]')).to_have_value("Kept title")
    form.locator('input[value="requirements_analysis"]').check(force=True)
    expect(form.locator('[name="requirement_text"]')).to_have_value("Kept text")


def test_member_works_but_does_not_approve(page: Page, new_page):
    open_view(page, "Team")
    page.get_by_role("button", name="Add user").click()
    form = page.locator("#user-form")
    username = f"ann.{SUFFIX}"
    form.get_by_label("Name", exact=True).fill("Ann Tester")
    form.get_by_label("User name").fill(username)
    form.get_by_role("button", name="Add", exact=True).click()
    temporary = page.locator("#temporary-password").inner_text()
    page.get_by_role("button", name="Done").click()
    expect(page.locator("#users")).to_contain_text(username)

    member = new_page(viewport={"width": 375, "height": 812})
    log_in(member, username, "wrong password")
    expect(member.locator(".form-error")).to_have_text("The user name or the password is wrong")
    log_in(member, username, temporary)
    choose_password(member, temporary, f"long enough {SUFFIX}")
    expect(member.get_by_role("heading", level=1)).to_have_text("Work")
    member.get_by_role("tab", name="Stories").click()
    member.locator("#task-list .link.strong").filter(has_text=STORY).click()
    member.locator("#task-list tbody tr").first.get_by_role("link").click()
    expect(member.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    expect(member.get_by_role("button", name="Approve")).to_have_count(0)
    expect(member.get_by_role("button", name="Delete task")).to_have_count(0)
    assert member.evaluate("document.documentElement.scrollWidth") <= 375

    row = page.locator("#users tr").filter(has_text=username)
    row.get_by_role("button", name="Remove access").click()
    page.get_by_role("dialog").get_by_role("button", name="Remove access").click()
    expect(row).to_contain_text("no access")
    open_view(member, "Domains")
    expect(member.locator("#login-form")).to_be_visible()
    row.get_by_role("button", name="Give access back").click()
    expect(row.get_by_role("button", name="Remove access")).to_be_visible()


def test_first_document_belongs_to_the_domain_created_with_it(new_page):
    page = new_page()
    log_in(page, ADMIN, CHANGED_PASSWORD)
    # As on the first start, when there is no domain yet.
    page.route("**/api/domains?status=active", lambda route: route.fulfill(json={"domains": []}))
    page.route("**/api/knowledge/documents", lambda route: route.fulfill(json={"documents": []}))
    open_view(page, "Knowledge")
    page.get_by_role("button", name="Create a domain").click()
    page.unroute("**/api/domains?status=active")
    name = f"First {SUFFIX}"
    form = page.locator("#domain-form")
    form.get_by_label("Name").fill(name)
    form.get_by_role("button", name="Create domain").click()
    expect(page.locator("#scope option:checked")).to_have_text(name)
    add_document(page, "First rules", LIMIT_RULE, name)


def test_a_slow_page_does_not_change_the_address_of_the_next_one(page: Page):
    open_view(page, "Account")
    page.evaluate("""() => {
        const send = window.fetch;
        window.fetch = async (path, options) => {
            if (path === "/api/domains") await new Promise(resolve => setTimeout(resolve, 500));
            return send(path, options);
        };
    }""")
    open_view(page, "Work")
    open_view(page, "Account")
    page.wait_for_timeout(1000)
    expect(page).to_have_url(re.compile("#/account$"))
    page.reload()


def test_a_newer_version_is_shown_after_a_conflict(page: Page, new_page):
    choose(page, "test_plan", title=f"Two editors {SUFFIX}", requirement_text=REQUIREMENT)
    run_task(page)
    other = new_page()
    log_in(other, ADMIN, CHANGED_PASSWORD)
    expect(other.get_by_role("heading", level=1)).to_have_text("Work")
    other.goto(page.url)
    for editor, text in ((page, "Text of the first"), (other, "Text of the second")):
        editor.get_by_role("button", name="Edit", exact=True).click()
        editor.locator('#result-form [name="summary"]').fill(text)
    other.get_by_role("button", name="Save version 2").click()
    toast(other, "Version 2 saved.")
    save = page.get_by_role("button", name="Save version 2")
    save.click()
    toast(page, "Version 2 was saved in the meantime")
    # The message leaves the buttons free.
    save.click(trial=True, timeout=2000)
    page.locator('[data-action="edit-cancel"]').click()
    page.get_by_role("dialog").get_by_role("button", name="Leave").click()
    expect(page.locator("#result-view .lead")).to_have_text("Text of the second")

    # The page of the other person is older now, and the editor still opens the newest version.
    page.get_by_role("button", name="Edit", exact=True).click()
    page.locator('#result-form [name="summary"]').fill("Third text")
    page.get_by_role("button", name="Save version 3").click()
    toast(page, "Version 3 saved.")
    other.get_by_role("button", name="Approve").click()
    other.get_by_role("dialog").get_by_role("button", name="Approve").click()
    toast(other, "Version 3 was saved in the meantime")
    expect(other.locator("#result-view .lead")).to_have_text("Third text")


def test_only_spaces_are_not_a_task(page: Page):
    choose(page, "test_plan", title="   ", requirement_text="  ")
    page.locator("#task-form").get_by_role("button", name="Run task").click()
    toast(page, "Fill in: Title, What is being released.")
    expect(page).to_have_url(re.compile("#/new$"))


def test_unsaved_text_of_a_document_is_not_lost(page: Page):
    open_view(page, "Knowledge")
    page.get_by_role("button", name="Write text").click()
    form = page.locator("#context-form")
    text = form.get_by_role("textbox", name="Text")
    text.fill("A long text")
    page.once("dialog", lambda dialog: dialog.dismiss())
    form.get_by_role("button", name="Cancel").click()
    expect(text).to_have_value("A long text")
    page.once("dialog", lambda dialog: dialog.accept())
    form.get_by_role("button", name="Cancel").click()
    expect(form).to_have_count(0)


def test_long_name_of_a_domain_leaves_room_for_titles(page: Page):
    page.route("**/api/domains", lambda route: route.fulfill(json={"domains": [{
        "domain_id": "long", "name": "Payments and refunds of players in all countries and currencies of the platform", "context_files_count": 0,
    }]}))
    page.route("**/api/tasks?*", lambda route: route.fulfill(json={"total": 1, "tasks": [{
        "task_id": "task-1", "task_type": "test_plan", "state": "failed", "domain_id": "long", "created_by": "Ann Tester",
        "created_at": "2026-01-01T10:00:00Z", "input": {"input": {"title": "Regression of the shop before the release"}},
    }]}))
    open_view(page, "Account")
    open_view(page, "Work")
    title = page.locator("#task-list tbody td").first
    expect(title).to_contain_text("Regression")
    assert title.bounding_box()["width"] > 300
    page.unroute("**/api/domains")
    page.unroute("**/api/tasks?*")


def test_task_is_cancelled_and_deleted(page: Page):
    token = page.request.get(f"{BASE_URL}/api/auth/me").json()["csrf_token"]
    title = f"Cancel me {SUFFIX}"
    # Several at once, so the last one certainly waits.
    for _ in range(4):
        response = page.request.post(f"{BASE_URL}/api/tasks", headers={"X-CSRF-Token": token}, data={
            "task_type": "test_plan", "input": {"title": title, "requirement_text": "x"},
        })
    task_id = response.json()["task_id"]
    cancelled = page.request.post(f"{BASE_URL}/api/tasks/{task_id}/cancel", headers={"X-CSRF-Token": token})
    page.goto(f"{BASE_URL}/#/task/{task_id}")
    if cancelled.ok:
        expect(page.locator("#result-state")).to_have_text("Cancelled")
        expect(page.get_by_role("button", name="Try again")).to_be_visible()
    page.get_by_role("button", name="Delete task").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Work")
    assert page.request.get(f"{BASE_URL}/api/tasks/{task_id}").status == 404


def test_logout(page: Page):
    open_view(page, "Account")
    page.get_by_role("button", name="Log out").click()
    expect(page.locator("#login-form")).to_be_visible()
    assert page.request.get(f"{BASE_URL}/api/tasks").status == 401
