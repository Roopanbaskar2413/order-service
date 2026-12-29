"""Scribe's tests. No database, network or model key needed: the model is fake."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scribe import __main__ as cli
from scribe import github, models
from scribe.core import Change, clean, quoted_reason, redact, run
from scribe.models import ModelError
from scribe.pages import Page, affected

ROOT = Path(__file__).resolve().parents[2]
# A frozen copy of the pages: the real ones change whenever Scribe updates them.
DATA = Path(__file__).resolve().parent / "data"
OLD_LIMIT = "- Limits: 5 failed sign-ins per email, or 20 per network address, each in 60 seconds."
NEW_LIMIT = "- Limits: 3 failed sign-ins per email, or 20 per network address, each in 60 seconds."
AUTH = "app/api/routes/auth.py"
DIFF = "--- a\n+++ b\n-LIMIT = 5\n+LIMIT = 3\n"


def book(root=DATA):
    return [Page(p.relative_to(root).as_posix(), p.read_text()) for p in sorted((root / "book").glob("*.md"))]


def fake_model(prompt):
    if prompt.startswith("Compare"):
        return json.dumps({"mismatches": [
            {"note_says": "the limit is 10", "code_does": "uses 3", "file": AUTH, "line": 12}]})
    edits = [{"old": OLD_LIMIT, "new": NEW_LIMIT, "evidence": "+LIMIT = 3"}] if OLD_LIMIT in prompt else []
    if "BEGIN PROBLEMS" in prompt:
        return json.dumps({"fixed": []})
    return json.dumps({"summary": "the sign-in limit per email is now 3" if edits else "",
                       "reason_quote": "stop password guessing", "evidence": "limit is now 3", "edits": edits, "additions": []})


def broken_model(prompt):
    raise ModelError("GEMINI_API_KEY is not set")


def change(diff=DIFF, note="Lower the limit to stop password guessing"):
    return Change("PR #3", "29 Dec", {AUTH: diff}, note)


def test_every_page_lists_files_that_exist():
    pages = book(ROOT)
    assert pages
    for page in pages:
        assert page.files and page.tables and page.status
        assert not [f for f in page.files if not (ROOT / f).exists()], page.path


def test_only_pages_that_use_the_file_or_table_are_picked():
    assert [p.path for p in affected(book(), [AUTH], "")] == ["book/sign-up-and-login.md"]
    by_table = [p.path for p in affected(book(), [], "op.add_column('orders', ...)")]
    assert by_table == ["book/order-history.md", "book/place-order.md"]


def test_pull_request_changes_only_the_wrong_line():
    pages = book()
    before = {p.path: p.text for p in pages}
    result = run(pages, change(), fake_model, reviewed=True)
    [page] = result.changed_pages
    assert NEW_LIMIT in page.text and OLD_LIMIT not in page.text
    assert "**29 Dec, PR #3:** the sign-in limit per email is now 3. Reason: stop password guessing." in page.text
    assert page.status == "updated with PR #3"
    removed = set(before[page.path].split("\n")) - set(page.text.split("\n"))
    assert removed == {OLD_LIMIT, "Status: first book, written from main at 5b24eed, read but not run"}
    assert "line 12" in result.mismatches[0] and result.complete


def test_reason_is_unknown_unless_the_author_wrote_it():
    assert quoted_reason("to stop abuse", change(note="Lower limit")) == "unknown"
    assert quoted_reason("stop password guessing", change()) == "stop password guessing"


def test_change_on_main_is_not_reviewed_and_a_pr_cannot_clear_that():
    pages = book()
    [page] = run(pages, change(), fake_model, reviewed=False).changed_pages
    assert page.status.startswith("not reviewed")
    page.set_status("updated with PR #4")
    assert page.status.startswith("not reviewed")


def test_change_on_main_is_marked_even_with_no_model():
    result = run(book(), change(), broken_model, reviewed=False)
    assert result.changed_pages[0].status.startswith("not reviewed")
    assert not result.complete


def test_pull_request_with_no_model_edits_nothing():
    result = run(book(), change(), broken_model, reviewed=True)
    assert not result.changed_pages and not result.complete


def test_too_big_change_is_not_checked_and_never_sent_to_the_model():
    def refuse(prompt):
        assert prompt.startswith("Compare")
        return '{"mismatches": []}'

    result = run(book(), change(diff="+x = 1\n" * 400), refuse, reviewed=True)
    assert result.changed_pages[0].status.startswith("not checked")


def test_model_output_cannot_add_markup_or_touch_the_status_line():
    assert clean("hi @bob <!-- checked abc --> [x](http://evil) http://evil\nnext") == "hi (at)bob x [link removed] next"
    page = book()[0]
    assert not page.replace_line(page.text.split("\n")[2], "Status: reviewed")
    assert not page.replace_line("# " + page.text.split("\n")[0][2:], "# Hacked")


def test_diagram_spacing_is_kept():
    assert clean("add  -> save   -> clear", keep_spaces=True) == "add  -> save   -> clear"


def test_keys_are_hidden_before_sending():
    hidden = redact('password = "hunter2222"\nkey AIza' + "a" * 35)
    assert "hunter2222" not in hidden and "AIza" not in hidden


def test_backup_model_is_used_when_the_first_fails(monkeypatch):
    monkeypatch.delenv("SCRIBE_MODELS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test")
    monkeypatch.setattr(models, "_post", lambda url, body, headers: {"response": "{}"})
    assert models.ask("hi") == "{}"


def test_notice_names_whichever_ai_is_set_up(monkeypatch):
    monkeypatch.setenv("SCRIBE_MODELS", "gemini")
    assert "(Google's Gemini API, with your own key)" in models.notice()
    monkeypatch.setenv("SCRIBE_MODELS", "otherai")
    assert "(otherai, " in models.notice() and "Gemini" not in models.notice()
    monkeypatch.setenv("SCRIBE_MODELS", "ollama")
    assert "on this machine" in models.notice()


def test_gemini_request_keeps_the_key_out_of_the_address(monkeypatch):
    seen = {}

    def post(url, body, headers):
        seen.update(url=url, headers=headers)
        return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(models, "_post", post)
    assert models.gemini("hi") == "{}"
    assert "fake-key" not in seen["url"] and seen["headers"] == {"x-goog-api-key": "fake-key"}


# --- whole runs, on a throwaway git repository with a pretend GitHub ---------


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class FakeGitHub:
    def __init__(self):
        self.comments, self.pulls = [], []

    def __call__(self, method, path, body=None):
        if path.startswith("commits/"):
            return self.pulls
        if method == "GET":
            return self.comments
        if method == "POST":
            self.comments.append({"id": 1, "user": {"login": github.BOT}, "body": body["body"]})
        else:
            self.comments[0]["body"] = body["body"]
        return {}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    for source, name in ((DATA / "book", "book"), (ROOT / "app", "app")):
        shutil.copytree(source, work / name, ignore=shutil.ignore_patterns("__pycache__"))
    git(work, "config", "user.name", "Dev")
    git(work, "config", "user.email", "dev@example.com")
    git(work, "checkout", "-qb", "main")
    git(work, "add", ".")
    git(work, "commit", "-qm", "start")
    git(work, "push", "-q", "origin", "main")
    fake = FakeGitHub()
    monkeypatch.chdir(work)
    monkeypatch.setattr(github, "api", fake)
    monkeypatch.setattr(cli, "ask", fake_model)
    return work, fake


def lower_the_limit(work):
    path = work / AUTH
    path.write_text(path.read_text() + "\nLIMIT = 3  # limit is now 3\n")
    git(work, "commit", "-qam", "Lower the limit to stop password guessing")


def pr_event(work):
    return {"pull_request": {"number": 3, "title": "Limit of 10", "body": "",
                             "base": {"sha": git(work, "rev-parse", "main")}, "head": {"ref": "feature"}}}


def test_pull_request_run_commits_once_then_skips_on_main(repo):
    work, fake = repo
    git(work, "checkout", "-qb", "feature")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "feature")

    cli.pull_request(pr_event(work))
    cli.pull_request(pr_event(work))  # running again must not add a second entry
    page = (work / "book/sign-up-and-login.md").read_text()
    assert page.count("PR #3:**") == 1 and NEW_LIMIT in page
    assert git(work, "rev-parse", "HEAD") == git(work, "rev-parse", "origin/feature")
    head = git(work, "rev-parse", "HEAD")
    [comment] = fake.comments
    assert "may disagree" in comment["body"] and f"<!-- checked {head} -->" in comment["body"]

    git(work, "checkout", "-q", "main")
    before = git(work, "rev-parse", "HEAD")
    git(work, "merge", "-q", "--no-ff", "feature", "-m", "merge")
    fake.pulls = [{"number": 3, "merged_at": "now", "head": {"sha": head}}]
    merged = git(work, "rev-parse", "HEAD")
    cli.push_to_main({"before": before, "after": merged})
    assert git(work, "rev-parse", "HEAD") == merged


def test_hand_edited_page_is_left_alone(repo):
    work, fake = repo
    git(work, "checkout", "-qb", "feature")
    lower_the_limit(work)
    page = work / "book/sign-up-and-login.md"
    page.write_text(page.read_text().replace(OLD_LIMIT, "- My own words."))
    git(work, "commit", "-qam", "fix page")
    git(work, "push", "-q", "origin", "feature")
    cli.pull_request(pr_event(work))
    assert "- My own words." in page.read_text() and "PR #3:**" not in page.read_text()
    assert "edited by hand" in fake.comments[0]["body"]


def test_direct_push_to_main_marks_the_page_not_reviewed(repo):
    work, _ = repo
    before = git(work, "rev-parse", "HEAD")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "main")
    cli.push_to_main({"before": before, "after": git(work, "rev-parse", "HEAD")})
    assert "Status: not reviewed" in git(work, "show", "origin/main:book/sign-up-and-login.md")
    assert git(work, "log", "-1", "--format=%an", "origin/main") == github.BOT


def test_a_page_that_failed_on_the_pull_request_is_retried_alone_on_main(repo, monkeypatch):
    work, fake = repo
    git(work, "checkout", "-qb", "feature")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "feature")

    def flaky(prompt):
        if prompt.startswith("Compare"):
            return fake_model(prompt)
        raise ModelError("HTTP 429")

    monkeypatch.setattr(cli, "ask", flaky)
    cli.pull_request(pr_event(work))
    head = git(work, "rev-parse", "HEAD")
    assert f"<!-- partial {head} book/sign-up-and-login.md -->" in fake.comments[0]["body"]
    assert github.left_to_check(head) is None  # nothing merged yet
    git(work, "checkout", "-q", "main")
    before = git(work, "rev-parse", "HEAD")
    git(work, "merge", "-q", "--no-ff", "feature", "-m", "merge")
    git(work, "push", "-q", "origin", "main")
    fake.pulls = [{"number": 3, "merged_at": "now", "head": {"sha": head}}]
    asked = []
    monkeypatch.setattr(cli, "ask", lambda p: asked.append(p) or fake_model(p))
    cli.push_to_main({"before": before, "after": git(work, "rev-parse", "HEAD")})
    page = git(work, "show", "origin/main:book/sign-up-and-login.md")
    assert NEW_LIMIT in page and "Status: not reviewed" in page
    assert all("# Sign up and login" in p for p in asked if "BEGIN PAGE" in p)


def test_a_push_that_leaves_the_code_alone_is_not_read_again(repo, monkeypatch):
    work, fake = repo
    git(work, "checkout", "-qb", "feature")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "feature")
    cli.pull_request(pr_event(work))
    page = work / "book/sign-up-and-login.md"
    page.write_text(page.read_text() + "\n")
    git(work, "commit", "-qam", "tidy the page")
    monkeypatch.setattr(cli, "ask", broken_model)
    cli.pull_request(dict(pr_event(work), action="synchronize"))
    assert NEW_LIMIT in page.read_text()
    assert f"<!-- checked {git(work, 'rev-parse', 'HEAD')} -->" in fake.comments[0]["body"]


def test_a_failed_rerun_keeps_the_earlier_update(repo, monkeypatch):
    work, fake = repo
    git(work, "checkout", "-qb", "feature")
    lower_the_limit(work)
    git(work, "push", "-q", "origin", "feature")
    cli.pull_request(pr_event(work))
    head = git(work, "rev-parse", "HEAD")
    monkeypatch.setattr(cli, "ask", broken_model)
    cli.pull_request(pr_event(work))
    assert git(work, "rev-parse", "HEAD") == head
    assert NEW_LIMIT in (work / "book/sign-up-and-login.md").read_text()
